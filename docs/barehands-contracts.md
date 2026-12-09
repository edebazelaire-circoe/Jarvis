# Bare Hands V1 — contrats, schémas et frontière clean-room

**« Bare Hands » (deux mots) est le sous-système natif dont parle ce document.**
« Barehands » (un mot) est le tableau amont AGPL, un processus séparé qui n'a
rien de commun avec lui sauf le nom. La convention est énoncée une seule fois,
dans `docs/ARCHITECTURE.md`, « Two subsystems, one word ». Les identifiants
(`barehands_test_mode`, `/api/barehands`, `JarvisBarehands`) ne la suivent pas
et ne le peuvent pas : la règle porte sur la prose.

> **Note de remplacement (jarvis-settings-ui-reorganization, Slices 06 à 09).** L'onglet Expérimental des Réglages
> n'existe plus. Les préférences ordinaires de Bare Hands sont dans **Réglages › Interface & interactions › Bare Hands**
> (section `bare_hands`), le test, l'enregistrement et la lecture de diagnostic à l'écran dans **Avancé & diagnostic ›
> Labs & outils de test › Bare Hands · essais** (`barehands_lab`), l'état en lecture seule dans **Avancé & diagnostic ›
> Diagnostics**, la porte de test de la scène dans **Avancé & diagnostic › Scène constellation** (`scene_gate`).
> L'identifiant `experimental` n'est plus un alias depuis la Slice 09 (`docs/legacy/settings-tab-aliases.md`). Les
> mentions de « l'onglet Expérimental » ci-dessous sont historiques : elles désignent ces entrées.

Contrat de référence des interfaces Bare Hands V1. Implémentation canonique :
`jarvis/runtime/control_center_barehands_contracts.js`
(`window.JarvisBarehandsContracts`), logique pure, sans DOM ni réseau ni
horloge, couverte par `tests/unit/test_barehands_contracts_js.py`.

Ce module **nomme**, il n'exécute pas. Les moteurs (suivi, gestes, pincement,
résolution de cible, interaction, outils, calibration) arrivent dans les Slices
suivantes et se branchent derrière ces noms. Aucun module n'a le droit de
redéfinir localement un nom qui vit ici.

## Un refus codé plutôt qu'un défaut plausible

Règle qui traverse tout ce fichier, et le seul endroit où la lire.

Partout où une valeur fausse deviendrait **indiscernable d'une valeur vraie**,
le contrat lève un `BareHandsSchemaError` portant un `code` stable,
journalisable tel quel — il ne rend pas un défaut d'apparence normale. Une
piste sans identité, une zone hors table, un état de capture inconnu, un
pincement sans coordonnées, un numéro de schéma étranger, une calibration
impossible : refus.

L'**absence**, elle, reste permise partout où un défaut a un sens : un champ
non fourni prend le défaut documenté, parce que personne n'a rien dit. C'est
l'inconnu qui se refuse, pas le silence.

Deux exceptions assumées, parce qu'elles normalisent un schéma **stocké** et
non un événement : `normalizeSettings` et `normalizeHandProfile` bornent les
valeurs hors plage au lieu de les refuser, et `normalizeTool` retombe sur
`pointer`. Un événement d'interaction, lui, refuse un outil inconnu.

Décisions produit adossées à ce contrat :
`tasks/jarvis-bare-hands-v1/docs/01-decision-log.md` (citées ci-dessous par leur
numéro) et `tasks/jarvis-bare-hands-v1/docs/02-architecture.md` (par leur §).

## Frontière clean-room

- Aucune ligne de l'amont Barehands (AGPL) n'est reprise, ni dans ce contrat ni
  dans le reste de l'implémentation native (décision 33). Les vocabulaires
  (gestes, régions, phases) sortent du journal de décisions, pas d'une source
  amont.
- `third_party/barehands/` est entièrement ignoré par git ; seuls `README.md` et
  `LOCK.json` sont versionnés.
- MediaPipe (Apache-2.0) n'atteint la page qu'à travers la liste blanche fermée
  de `jarvis/runtime/barehands_test_mode.py::ASSETS` : un nom absent de cette
  table répond 404, quel que soit l'état du disque.
- Le paquet Windows (décision D5, les deux canaux) livre **exactement** cette
  liste blanche sous `assets/barehands`, épinglée par SHA-256 depuis les mêmes
  sources que `third_party/LOCK.json`, avec le texte Apache-2.0 et un NOTICE ;
  l'instantané amont Barehands (AGPL) reste exclu de tous les canaux
  (`docs/windows-packaging.md` › *Bare Hands assets*). Le produit installé les
  lit sans `JARVIS_BAREHANDS_VENDOR_DIR` (`vendor_root`).
- Les indices de points MediaPipe ne figurent **que** dans
  `adapters.MEDIAPIPE_LANDMARK`. Au-dessus de cette ligne, tout est exprimé en
  `HandFrame` neutre.

## Insertion dans la page

La page du Control Center ne charge aucun script externe : chaque module est un
repère commenté dans `control_center.html`, substitué côté serveur par
`ControlCenter.index()`. Le contrat a le couple
`BAREHANDS_CONTRACTS_SCRIPT_FILE` / `BAREHANDS_CONTRACTS_SCRIPT_MARKER`
(`jarvis/runtime/control_center.py`) et **précède** ses deux lecteurs :

```
…_BAREHANDS_CONTRACTS_JS__ → …_BAREHANDS_HAND_ART_JS__
→ …_BAREHANDS_TARGET_JS__
→ …_BAREHANDS_CALIBRATION_JS__
→ …_BAREHANDS_RECORDER_JS__
→ …_BAREHANDS_JS__ → …_BAREHANDS_HUD_JS__
→ …_BAREHANDS_COMMANDS_JS__ → …_BAREHANDS_REMOTE_JS__ → …_SCENE_PAGE_JS__
```

(`…_BAREHANDS_REMOTE_JS__` est arrivé avec la Slice 04 de
maestro-hands-welcome-open-pages : la cible de session et le flux de la main
vers Symphonia Desktop, § 18. Il lit `JarvisBarehands.remote` que le pointeur
pose, donc il vient après lui ; son bloc navigateur refuse de s'installer sans
cette surface, et cette panne n'emporte que lui.)

**Huit modules de page, et une seule balise `<script>` pour tout.** La page
servie concatène ces huit-là, les six modules de scène, la chronologie, le Test
Lab et ~2500 lignes de logique de page dans **un** `<script>` : une levée non
rattrapée au chargement d'un module y avorte donc tout ce qui suit, alors que
sous node, où chaque module est un `require()` séparé, elle ne tuait que le
module. Tout refus de chargement est par conséquent **confiné** — la cause part
dans la console sous un nom cherchable, ce module seul reste absent, le reste de
la page vit. Le refus n'est pas adouci, son rayon l'est. Le module qui lève le
plus tôt n'est même pas un module Bare Hands : c'est
`control_center_scene_interact.js`, inséré bien avant, et une levée nue y
blanchissait le Control Center entier.

(`…_BAREHANDS_TUTORIAL_JS__` est arrivé à la Slice 09 et **reparti à la
Slice 07B** : le parcours de tutoriel a été retiré, son module supprimé, son
repère avec. L'enregistreur suit donc désormais directement la calibration.
Voir § 13.)

(`…_BAREHANDS_CALIBRATION_JS__` est arrivé à la Slice 08 : le parcours de
calibration et la coque de surimpression. Il lit les contrats et **se fait
lire** par le pointeur, qui pose `JarvisBarehands.calibrate()` sur sa surface —
et cette surface est **gelée**, donc impossible à compléter après coup. Servi
trop tard, la page casse à l'insertion et non trois clics plus tard, ce qui est
exactement le but.)

(`…_BAREHANDS_COMMANDS_JS__` est arrivé à la Slice 12 : le canal de commandes
du cerveau lit `window.JarvisBarehands`, que le pointeur pose, donc il vient
après lui. Son bloc navigateur **refuse de s'installer** sans cette surface,
pour que l'ordre casse à l'insertion et non trois clics plus tard.)

(`…_BAREHANDS_TARGET_JS__` est arrivé à la Slice 05 : il lit les contrats et se
fait lire par le pointeur, donc il vit exactement entre les deux.)

(`…_BAREHANDS_HAND_ART_JS__` est arrivé avec la carte d'aide : c'est le
vocabulaire de dessin des mains schématiques, § 15 ci-dessous. Il ne lit
**rien** — pas même les contrats — donc son rang n'est contraint que par ses
lecteurs, et ils sont de part et d'autre de la page : la calibration (servie
très tôt) et le contrôle du haut-gauche (servi très tard). Il passe donc en
tête, juste après les contrats, par convention de rangement. Servi trop tard,
c'est la calibration qui casserait à l'insertion.)

(`…_BAREHANDS_HUD_JS__` est arrivé avec le contrôle de cycle de vie de la barre
du haut : il lit `window.JarvisBarehands` **et** la couture de diffusion du
cycle de vie que le pointeur pose dessus, donc il vient après lui. Son bloc
navigateur refuse de s'installer sans l'une ou l'autre, et refuse aussi sans
l'emplacement `#barehandsHud` déclaré dans la page — trois refus nommés plutôt
qu'un contrôle muet ou posé au hasard du `body`. L'ordre est asserté par
`test_barehands_hud_js::test_the_page_serves_the_pointer_before_the_hud_that_subscribes_to_it`.)

La Slice 06 n'ajoute **aucun** module de page, mais elle ajoute une dépendance :
le bloc navigateur du pointeur lit `JarvisSceneInteract` au chargement (la
géométrie de la scène, où vivent les décisions 18 et 19). Ce module est inséré
bien plus haut (`…_CONTROL_CENTER_SCENE_INTERACT_JS__`), et l'ordre est
asserté par
`test_barehands_interaction_js::test_the_page_serves_the_scene_geometry_before_the_pointer_that_reads_it` :
servi après le pointeur, la page casserait à l'insertion — pas à l'usage.

L'ordre est vérifié par
`test_barehands_contracts_js::test_the_page_serves_the_contracts_before_everything_that_reads_them`.

## 1. Cycle de vie

`LIFECYCLE` = `off` | `sleep` | `active` | `error`. Les trois premiers sont les
états d'usage de la décision 4 : `OFF` libère la caméra, `SLEEP` garde un
guetteur léger, `ACTIVE` interagit. Implémenté par `createController` dans
`jarvis/runtime/control_center_barehands.js` (Slice 02).

`ERROR` s'y ajoute à la Slice 02 : sans lui, une caméra refusée, une webcam
occupée ou un modèle absent se liraient `off`, c'est-à-dire « l'utilisateur l'a
voulu », et la panne disparaîtrait de l'état. Comme `OFF` il ne tient rien — la
caméra, le modèle, la vidéo et la boucle d'images sont rendus **avant** qu'il
soit publié — mais il dit « arrêté sans l'avoir demandé ». Le motif précis vit
à côté, dans le `code` du statut (`camera_denied`, `camera_busy`,
`camera_missing`, `camera_ended`, `assets_missing`, `tracking_failed`…), jamais
aplati dans l'état. On en sort en rallumant : le bouton du bandeau devient
« Réessayer » et `activate()` rallume avant de réveiller.

**On en sort aussi en éteignant**, et il a fallu le dire : `setEnabled(false)`
appelle `controller.disable()` quel que soit l'état de départ. Ce qui protège
« Caméra refusée » d'être écrasé par « Barehands arrêté — caméra libérée » n'est
pas une garde à l'appel, c'est `wasOn = isEngagedState(state)` **dans**
`disable()` : depuis `ERROR` rien n'est tenu, donc `disable()` émet `off` et non
`disabled`, et `off` n'est pas notifié par `onStatus` — aucun toast ne part, et
celui de la panne garde l'écran avec sa cause réelle. Conditionner l'appel
laissait au contraire le contrôleur garé en panne après une extinction
explicitement demandée : interrupteur à faux, écran rouge, c'est-à-dire l'état
courant qui ment pour continuer de décrire un événement passé. Le toast est le
journal de l'événement ; l'état est l'état.

- `SLEEP_TIMEOUT_MS = 30000` — 30 s sans main exploitable ramène `ACTIVE` à
  `SLEEP` (décision 7). Jugé avant la lecture de la vidéo : une caméra figée
  rendort aussi.
- `WAKE_HOLD_MS = 1000` — durée de maintien de la posture C (décision 5).
- `WAKE_INTERVAL_MS = 200` — cadence du guetteur de `SLEEP`, soit les
  **5 images par seconde** promises ici et à l'écran. La valeur vit dans le
  contrat pour qu'un seul endroit la fixe : c'est une promesse affichée.
- `FAILURE_CODES` / `isFailureCode(value)` — le vocabulaire des `code` que porte
  un statut `error` : `camera_denied`, `camera_missing`, `camera_busy`,
  `camera_ended`, `camera_unsupported`, `assets_missing`, `webgl_unavailable`,
  `tracking_failed`, `overlay_failed`, `start_failed`. Le moteur possède les messages, le contrat
  possède les noms, et la parité est testée dans les deux sens : chaque code a
  son message, et toute autre clé de `MESSAGES` raconte le cycle de vie
  (`off`, `starting`, `sleep`, `active`, `woken`, `idle_sleep`, `disabled`) au
  lieu de motiver une panne.
- `overlay_failed` existe parce que la surimpression n'est pas le suivi : un
  anneau qui lève sortait sous `tracking_failed`, c'est-à-dire « caméra
  libérée », une cause inventée à la place de la vraie.
- `LIVE_LIFECYCLES` = `['sleep','active']` et `isLiveLifecycle(value)` — « Bare
  Hands fonctionne ». Un appelant teste ceci plutôt que `!== OFF`, qui rendrait
  une panne pour un fonctionnement : depuis `error`, couper l'interrupteur
  annonçait « Barehands arrêté — caméra libérée » par-dessus « Caméra refusée »,
  c'est-à-dire une phrase fausse à la place de la seule information utile.
  Côté moteur, `LIVE_STATES` / `isLiveState` en sont le miroir (le bloc pur est
  chargé seul par les tests node), et `isEngagedState` répond à l'**autre**
  question, que `!== OFF` confondait avec celle-ci : « quelque chose est-il tenu
  et à rendre ? » — la veille, l'interaction, et aussi un **démarrage encore en
  vol**, dont l'annulation est ce qui libère la caméra qui arrive. `error` n'en
  est pas : il a déjà tout rendu.
- `lifecycleOfControllerState(state)` lit les états du contrôleur
  (`off` / `starting` / `sleep` / `active` / `error`) dans ce vocabulaire.
  `starting` vaut `off` : rien n'interagit tant que la première image n'est pas
  suivie. `running`, l'ancien nom d'`active`, reste compris pour qu'un état
  journalisé avant la Slice 02 se relise encore.

### Transitions (Slice 02)

| De | Vers | Déclencheur |
|---|---|---|
| `off` | `sleep` | « Veille » sur le contrôle de la barre du haut (`enable()`), ou `activate()` qui allume d'abord |
| `sleep` | `active` | posture en C tenue `WAKE_HOLD_MS`, ou « Actif » sur le contrôle de la barre du haut (`activate()`) |
| `active` | `sleep` | « Veille » sur le contrôle de la barre du haut (`sleep()`), ou `SLEEP_TIMEOUT_MS` sans main exploitable |
| `sleep` / `active` / `starting` / `error` | `off` | « Éteint » sur le contrôle de la barre du haut (`disable()`), ou `pagehide` |
| `sleep` / `active` / `starting` | `error` | caméra refusée, occupée, coupée, modèle absent, suivi en échec |
| `error` | `sleep` | rallumage explicite depuis le contrôle de la barre du haut |

Allumer mène à `sleep`, jamais directement à `active` : rien n'interagit tant
que l'utilisateur n'a pas réveillé. Le guetteur de `SLEEP` ne lance son
inférence qu'une fois par `wakeIntervalMs` (200 ms, soit 5 images/s) et ne
calcule ni jeton, ni survol, ni clic ; `ACTIVE` suit chaque image.

### Le sélecteur de cycle de vie visible par l'utilisateur

**Le contrôle de cycle de vie est la surface canonique du cycle de vie.** Depuis la
refonte roue/Dossier (Slice 03), tant que la roue d'outils est affichée (le défaut),
ce contrôle est caché et c'est la roue, catégorie **Sélection** (Souris / Bare Hands,
puis Bare Hands › Veille), qui le pilote par la même porte (`selectMethod`,
`control-center-shell.md` › *Selection method*) ; ce qui suit décrit le contrôle
lui-même, visible roue masquée.
`control_center_barehands_hud.js` dessine, en haut à gauche de l'écran
principal, un bouton carré de 64 px à icône de main en trait, et ouvre au clic
un sélecteur visuel à trois pastilles — le **même** motif de main, dans ses
trois variantes, directement cliquables. Ce n'est ni une liste déroulante, ni
un cycle aveugle, et ce n'est pas un bouton du `.dock` : le dock reste à
droite, la main est du côté gauche, avec la palette d'outils.

**Roue d'outils allumée, le sélecteur passe dans Sélection** (handoff
`jarvis-board-orbital-ui-workspace-rail`, Slice 03, D5). La méthode de
Sélection de la roue (`control_center_input_arbitration.js`, contrat
`docs/control-center-shell.md` › Selection method) est une **projection** de
ce même cycle de vie : Souris = `off`, Bare Hands = `sleep`/`active`, panne
montrée Bare Hands avec son `code`, démarrage avec son compteur. Elle passe par
les **mêmes portes**, exportées par ce contrôle :
`JarvisBarehandsHudControl.selectMethod('mouse' | 'bare_hands')` = `choose('off')`
/ `choose('active')`, sans état de plus. Tant que `#toolWheel` n'est pas
`hidden`, la feuille de ce module retire le bouton du haut-gauche et la bande
d'outils de la vue par défaut (`body:has(#toolWheel:not([hidden]))`) ; roue
éteinte, ils reviennent. `disable({reason})` accepte un motif qui ne change que
la phrase du toast d'arrêt : `mouse_takeover` → « Souris reprise — Bare Hands
éteint ». « Souris » est `off` et jamais `sleep` : c'est le seul état où la
posture en C ne peut pas rendre la main, donc le retour à Bare Hands reste
explicite (roue, ou voix `barehands_activate`) par construction.
`JarvisBarehands.openFlow()` rend le parcours ouvert (`'calibration'`,
`'benchmark'`) ou `null` — le même garde que le refus d'un second parcours :
la reprise souris s'en abstient tant qu'il rend un nom, parce que ces parcours
se conduisent à la souris.

| Présentation | Quand | Rendu |
|---|---|---|
| `off` | `lifecycle === 'off'` | gris fortement atténué, aucun halo |
| `sleep` | `lifecycle === 'sleep'` | bleu Jarvis ordinaire, aucune emphase |
| `active` | `lifecycle === 'active'` | bleu électrique plus clair **et** halo discret. **Pas vert** |
| `starting` | `state === 'starting'` | bleu, bande de progression animée et **compteur de secondes** |
| `error` | `lifecycle === 'error'` | rouge, pastille d'alerte, `code` du motif affiché |

`starting` et `error` ne sont pas des modes sélectionnables : le sélecteur n'y
coche **aucune** pastille. Peindre une caméra refusée ou un démarrage en vol
comme un `off` dirait « l'utilisateur l'a voulu », ce que `ERROR` existe
précisément pour empêcher (§ 1). Le compteur de `starting` est une exigence de
la RÈGLE ZÉRO, pas une décoration : l'attente porte sur `getUserMedia`, donc sur
une invite de permission que rien ne borne, et sans compteur « ça travaille » et
« c'est figé » s'écrivent pareil.

Ce que chaque choix fait, sur les **mêmes portes** que le panneau et que la voix :

| Choix | Appels | Pourquoi |
|---|---|---|
| Éteint | `disable()` | écrit l'interrupteur maître à faux **et** rend la caméra : c'est le seul mode où la posture en C ne peut rien, et le seul qui survive au rechargement. Depuis `ERROR` aussi — voir plus bas |
| Veille | `sleep()` si actif, puis `enable()` **s'il reste quelque chose à faire** | `enable()` ne fait pas sortir d'`ACTIVE`, donc `sleep()` d'abord. `enable()` fait deux choses — écrire le maître et armer le guetteur — et n'est appelé que si l'une au moins manque : maître vrai **et** moteur vivant, il n'y a rien à écrire ; maître vrai mais moteur éteint (panne, démarrage avorté), il faut rarmer, et c'est le seul chemin public qui le fasse |
| Actif | `activate()`, puis `enable()` **si le maître est faux et que l'allumage a tenu** | `activate()` porte la chaîne entière (allumer, guetter, réveiller) en une attente ; `enable()` vient **après**, sans quoi il laisserait le contrôleur en `starting`, où `activate()` n'a rien à réveiller. Là il n'est plus que de la persistance : un allumage qui vient d'échouer ne s'enregistre pas comme un souhait exaucé, et le réécrire relancerait un second démarrage pour la même panne |

Aucun de ces chemins n'écrit un réglage qui ne changerait rien : une écriture
par clic n'est pas une garantie de plus, c'est un aller-retour serveur. La garde
se lit sur le **dernier instantané de la couture** — l'autorité — jamais sur une
copie tenue par le contrôle.

Le contrôle **ne tient aucun cycle de vie** : pas de variable d'état, pas
d'optimisme local. Une seconde mémoire ici est la dérive que la décision 7
interdit — un réveil en C, un retour en veille après 30 s ou une caméra refusée
changeraient l'état sans que le bouton le sache.

### Bare Hands dans l'édition produit (maestro-hands-welcome-open-pages, Slice 04b)

Décision Humain D5 : la personne utilise le Maestro **installé**, donc l'édition `presentation`, où les surfaces de
développement sont cachées (`docs/control-center-shell.md` › *Product edition UI*). Depuis que le paquet livre les
modèles MediaPipe (D5, `vendor_root`), Bare Hands peut y tourner ; en **mode assistant** (le cerveau est le PA, qui
l'allume par la capacité `barehands`, contrat C3) il y est un **geste du produit**.

**Une classe de surface, posée par le serveur.** `ControlCenter.index` écrit sur `<html data-barehands-surface>` la
valeur de `barehands_test_mode.page_surface(assistant=, assets_installed=)` — le mode de **ce** processus et les
modèles requis (`REQUIRED_ASSETS`) du dossier que la page lira (`barehands_vendor_root`), relus à chaque service de
la page et journalisés quand ils changent (`barehands.page_surface` : `info`, `warning` pour `unavailable`, avec les
fichiers manquants ; dossier illisible : `barehands.page_surface_unreadable` en `error`, page servie en `developer`).
La page la lit une fois (`JarvisBarehandsCore.pageOffer`, exposée par `JarvisBarehands.offer()` :
`{surface, code, note, reason}` ; toute valeur inconnue, marquage non remplacé compris, vaut `developer`). Ni
l'édition ni le mode développeur n'entrent dans ce calcul : la règle unique de l'édition décide ensuite, pour toutes
les surfaces de la page, si une surface `developer` se montre.

| Édition | Mode | Modèles | `data-barehands-surface` | Ce que la personne voit |
|---|---|---|---|---|
| `presentation` | assistant | présents | `product` | roue Sélection › Bare Hands (et son second niveau), contrôle du haut-gauche roue éteinte, « La main pilote » (§ 18) ; Réglages › **Raccourcis et Bare Hands** › Bare Hands (sensibilité, veille, calibration). Bare Hands · essais et le diagnostic Bare Hands restent dans Avancé & Diagnostics, catégorie `developer` |
| `presentation` | assistant | absents | `unavailable` | Sélection › Bare Hands listé, `aria-disabled`, « modèles absents », la phrase entière dans son nom accessible et son infobulle, aucun second niveau ; Veille / Actif du contrôle du haut refusés **avant** toute demande de caméra (`barehands_assets_missing`, la même phrase) ; section des Réglages cachée (rien à régler) |
| `presentation` | local | — | `developer` | inchangé : roue et contrôle comme avant, section des Réglages réservée au mode développeur, carte « Raccourcis clavier » |
| `full` | assistant | présents / absents | `product` / `unavailable` | tout est montré (surfaces de développement visibles) ; sans modèles, la même entrée désactivée et le même refus |
| `full` | local | — | `developer` | inchangé |

`code` vaut `barehands_assets_missing`, celui de la capacité `barehands` du PA pour le même fait : la capacité n'est
annoncée que modèles présents (`ControlCenterBarehands.available`, même `vendor_root`), donc le PA et la page disent
la même chose. Le MCP `jarvis-barehands` du cerveau **local** n'est pas déclaré en `presentation`, mode assistant
compris (`jarvis/app.py`) : en mode assistant aucun cerveau local ne répond.

Code : `page_surface`, `page_surface_markup`, `PAGE_SURFACES` (`barehands_test_mode.py`),
`ControlCenter._barehands_page_surface`, `PAGE_SURFACE` / `pageOffer` (`control_center_barehands.js`), la garde de
`choose` (`control_center_barehands_hud.js`), `selectionItems(view, offer)` (`control_center_input_arbitration.js`),
`product.widened` (`control_center_settings_registry.js`). Tests : `test_barehands_page_surface.py` (la matrice côté
serveur, produit installé, journal), `test_barehands_product_edition_browser.py` (Chrome : `product`, `developer`,
`unavailable` en `presentation`), `test_input_arbitration_js.py`, `test_barehands_hud_js.py`,
`test_product_edition_ui_js.py`.

### Les actions rapides du clic droit (décisions 8 à 10, Slice 02 ; décision 65)

Le **même** bouton porte, au clic droit, les destinations secondaires de
Bare Hands — quatre à la Slice 02, cinq depuis la Slice 09 adaptative
(« Tester… », décision 65) — et rien d'autre :

| Entrée | Porte appelée | Note |
|---|---|---|
| Réglages… | `JarvisBarehands.showSettings()` | ouvre Réglages › Interface & interactions › Bare Hands (onglet Expérimental avant la Slice 06 de `jarvis-settings-ui-reorganization`) |
| Calibrer… | `JarvisBarehands.calibrate()` | la porte du bouton **et** de la voix, inchangée |
| Tester… | `JarvisBarehands.benchmark()` | le test (décisions 65 à 68) ; grisé sous `barehands_benchmark_lifecycle_off` quand Bare Hands est éteint |
| Aide · Gestes… | `JarvisBarehands.showHelp()` | crochet stable ; la Slice 04 en remplace le corps par la carte visuelle de la décision 15 |
| Diagnostic… | `JarvisBarehands.showDiagnostics()` | ouvre la **surface** d'enregistrement (§ 14) ; ni la sémantique ni la rétention ne changent |

**Deux absences font partie du contrat.** Aucune entrée d'activation ou de mode
(décision 9) : le cycle de vie appartient au clic gauche, et deux commandes pour
un même état finiraient par se contredire. Aucune entrée Tutoriel (décision 10) :
le parcours séparé cesse d'être une destination, la calibration enseigne
(décision 17).

Le menu n'est pas fabriqué par le module : `control_center.html` en possède un
seul, partagé (`.ctxmenu`, rang 80, au-dessus des sélecteurs qui sont à 36 ; le sélecteur de mode qui y était a été retiré par la Slice 02 de jarvis-board-ui-wheel-dossier-refactor),
et ce contrôle en devient un consommateur de plus par son point d'échappement
`run(act)`. `showMenu` et `closeMenu` sont **injectés** comme la surface et
l'horloge ; absents, le clic droit refuse sous `barehands_hud_menu_missing` et
le dit à l'écran, mais le bouton s'installe quand même — perdre les actions
rapides est moins grave que perdre le cycle de vie (décision 1).

**Équivalent clavier obligatoire** : la touche Menu et Maj+F10 sur le bouton
ouvrent le même menu, aux mêmes entrées. Comme la touche Menu produit *aussi* un
`contextmenu` dans les navigateurs, une garde de 700 ms — locale à ce contrôle,
sur le modèle des cartes d'agents — empêche l'ouverture double.

Une entrée qui ne se choisit pas **dit pourquoi** : elle porte sa raison dans son
libellé et se marque `aria-disabled` plutôt que `disabled`, pour rester
atteignable au clavier — un bouton réellement désarmé n'est jamais lu par un
lecteur d'écran, donc sa raison ne l'est pas non plus. Deux des trois refus de
`startCalibration` sont connaissables d'avance et sont affichés sous leur code du
moteur — `barehands_calibration_disabled` pour le réglage décoché,
`barehands_calibration_lifecycle_off` pour Bare Hands éteint ; le troisième,
`barehands_calibration_no_camera`, ne l'est **pas** et reste un refus à
l'exécution, parce que depuis une panne `activate()` peut parfaitement reprendre
la caméra et que griser l'entrée dirait « ça ne marchera pas » là où la vérité
est « il faut essayer pour savoir ».

### Ce que l'onglet Expérimental n'est plus (décision 14, Slice 02)

L'onglet est de la **configuration**, pas un tableau de bord d'interaction.
Trois blocs en sont sortis et ne doivent pas y revenir :

| Sorti | Où c'est désormais | Ce qui reste stocké |
|---|---|---|
| interrupteur maître `#f_barehands` et bandeau `#barehandsLifecycle` | le contrôle de la barre du haut (décision 1) | `enabled` — écrit, relu, normalisé |
| section **Outils** `#barehandsTools` | la palette de gauche de la Slice 03 | `tool` — `JarvisBarehands.tool()` inchangé |
| section **Tutoriel** `#barehandsTutorial` | rien : la calibration enseigne (décisions 10 et 17) | `tutorial_seen` — champ de compatibilité, § 13 |
| case **« Tutoriel déjà vu »** `#bh_tutorialSeen` (Slice 07B) | rien : le parcours qu'elle cochait n'existe plus | `tutorial_seen` — persisté, plus écrit |

**La propriété de l'écran a changé de main ; celle de la donnée, non.**
`SCHEMA_VERSION = 2` de `barehands_test_mode.py` ne bouge pas, les trois champs
restent écrits et relus. La migration de la commande `tutorial` a été faite à
la **Slice 07B** : alias déprécié vers la calibration, § 13. Ce qui reste dans
l'onglet : l'état, les assets, la dernière commande vocale, les six réglages
encore dessinés, la calibration et l'enregistrement de diagnostic.

Les sections que le menu sait viser sont nommées une seule fois, dans `SECTION`
de `control_center_barehands.js`, et publiées sur la surface gelée : un appelant
désigne une section par sa clé, jamais par un identifiant HTML recopié.

### La couture de diffusion du cycle de vie

`onStatus` est le seul point par lequel **toutes** les transitions passent :
l'écran, la voix et le canal MCP (qui appellent les mêmes portes), le réveil en
C dans la boucle d'images, le retour en veille après `SLEEP_TIMEOUT_MS`, la
panne et la reprise, l'arrêt au déchargement. Jusqu'ici elles n'atteignaient
l'écran que par `refreshPanel()`, qui ne peint **que l'onglet Expérimental
ouvert** : un contrôle vivant hors du modal n'avait rien à quoi se lier.

La surface gelée porte donc, sur le modèle exact de la couture de mesures
(§ 14) :

- `openLifecycleSeam(nom, consommateur)` — inscrit un consommateur sous un nom,
  et lui remet l'instantané **courant tout de suite**. Sans ce rejeu, un
  contrôle installé après la dernière transition partirait d'un état d'usine
  jusqu'à la suivante — c'est-à-dire, au rechargement, indéfiniment. Un
  consommateur qui n'est pas une fonction est refusé
  (`barehands_lifecycle_seam_invalid`) ;
- `closeLifecycleSeam(nom)` — retire ce nom-là, et seulement lui ;
- `lifecycleSeam()` — **qui** écoute. Sans lecture, « le bouton écoute » et
  « quelqu'un l'a effacé » s'écrivent pareil ;
- `lifecycleStatus()` — l'instantané, lisible sans s'abonner.

L'instantané porte `lifecycle`, `state`, `starting`, `code`, `title`,
`message`, `enabled` et `busy`. `starting` s'y dit explicitement parce que
`LIFECYCLE` ne le nomme pas et n'a pas à le nommer (§ 1) : le publier ici évite
que chaque abonné redécouvre un nom du moteur hors du moteur. Un instantané
identique au précédent **ne se republie pas** : `refreshPanel` est appelé par
des chemins qui ne touchent pas au cycle de vie (un curseur qu'on tire), et un
abonné ne doit pas avoir à distinguer « ça a changé » de « on a repeint ». Un
consommateur qui lève est journalisé et sauté ; il n'emporte ni l'autre, ni le
rafraîchissement du panneau.

### La couture de diffusion de l'outil courant (Slice 03)

Une **seconde** couture, et non un champ de plus dans la première. L'outil
n'est pas du cycle de vie : le contrat le range dans les réglages (§ 8), la
Slice 03 le dit mot pour mot — « le choix d'outil est une intention de session,
pas un cycle de vie » — et le canal de commandes refuse justement de router
`tool` avec les transitions (§ 12). Les fondre aurait fait repeindre le bouton
de cycle de vie à chaque changement d'outil et, pire, aurait fait de « l'outil
a changé » un événement de cycle de vie que le prochain lecteur croirait
autoritaire.

Elle publie **un seul fait** : `{tool}`, l'outil que les réglages appliquent.
Tout le reste — installé ou non, libellé, capacité — appartient au contrat et
se lit chez lui (`describeTools()`), jamais recopié dans un instantané qui
dériverait. La disponibilité (`busy`, `lifecycle`) voyage déjà sur la couture
de cycle de vie ; un abonné qui a besoin des deux **ouvre les deux**, ce qui
est exact plutôt que commode — c'est ce que fait la palette.

- `openToolSeam(nom, consommateur)` — inscrit sous un nom et rejoue
  l'instantané courant tout de suite. Sans ce rejeu, la palette afficherait
  « pointeur » jusqu'au premier changement, c'est-à-dire mentirait sur un
  réglage persisté à chaque rechargement. Un consommateur qui n'est pas une
  fonction est refusé (`barehands_tool_seam_invalid`) ;
- `closeToolSeam(nom)`, `toolSeam()`, `toolStatus()` — mêmes rôles et mêmes
  raisons que leurs homologues du cycle de vie.

`publishTools()` est appelé dans `refreshPanel()`, **juste après**
`publishLifecycle()` et **avant** le garde-fou `SET.open` : tout ce qui change
l'outil — `saveSettings` (l'écran, la palette, la console, la voix) et
`applyServerState` (le chargement, la réponse du serveur) — y finit, et publier
après le garde-fou n'aurait atteint la palette que l'onglet Expérimental
ouvert, c'est-à-dire précisément jamais. Même déduplication, même confinement
des levées : un consommateur qui lève est journalisé et sauté, sans emporter
son voisin ni le rafraîchissement du panneau.

## 2. Identité de main et de pointeur

L'expérience de clic envoyait **tous** ses événements sous `pointerId 9001`.
Ce littéral n'était pas un détail interne : `control_center_scene_page.js` et
`control_center.html` le lisaient (Slice 00, constat F2). Il devient une plage
possédée par ce contrat.

| Nom | Valeur | Rôle |
|---|---|---|
| `MAX_HANDS` | `2` | mains suivies en V1 |
| `POINTER_ID_BASE` | `9001` | identifiant de la fente 0 |
| `POINTER_ID_MAX` | `9002` | dernière fente |
| `POINTER_TYPE` | `'mouse'` | la sortie DOM reste une compatibilité (§7) |

- `pointerIdForSlot(slot)` — `0 → 9001`, `1 → 9002`. Hors plage : refus
  `barehands_slot_out_of_range`.
- `isBareHandsPointerId(id)` / `slotForPointerId(id)` — **le seul** test permis
  chez un consommateur. Personne ne recopie le littéral ; un test le vérifie
  sur `control_center_barehands.js`, `control_center_scene_page.js` et
  `control_center.html`.
- `createSlotAllocator(max)` — objet **gelé** portant `capacity`, `slot`,
  `pointerId`, `forget`, `retain`, `size` et `clear`. Une main garde sa fente
  tant qu'elle vit ; une fente libérée est réutilisée. Au-delà de `MAX_HANDS`
  la main surnuméraire reçoit `null` : elle est suivie, pas pointée, plutôt
  que de voler l'identité d'une autre.
  - `capacity` est une **constante** (les fentes qui existent) ; `size()` est
    l'**occupation** de l'instant (les fentes prises). Les deux se lisaient
    « size ».
  - `max` absent vaut `MAX_HANDS`. Toute autre valeur doit être un entier de
    1 à `MAX_HANDS` : `0`, `-1` et `'oops'` rendaient un allocateur qui marche
    alors que l'appelant s'est trompé. Refus
    `barehands_slot_capacity_invalid`.
  - `slot`, `pointerId`, `forget` et `retain` exigent une identité de main
    utilisable (`barehands_hand_track_id_missing`). `0` **en est une** ;
    `null`, `undefined` et la chaîne vide n'en sont pas. Deux clés normalisées
    différemment laissaient une piste fantôme occuper la fente 0 pour
    toujours — et la main suivante repartait à `9002`.
  - `pointerId` n'utilise pas `this` : `const {pointerId} = allocator` marche.

**Compatibilité.** La fente 0 vaut exactement l'identifiant d'hier : une main
seule produit les mêmes événements qu'avant la Slice 01. La seconde main, qui
parlait sous la même identité, a désormais la sienne.

### Formes du DOM (contrat inter-modules)

`DOM` possède les noms que trois modules partagent :

| Clé | Valeur | Lecteur |
|---|---|---|
| `rootId` / `rootSelector` | `jarvisHands` / `#jarvisHands` | `control_center.html` (exemption du balayage `inert`) |
| `tokenSelector` | `#jarvisHands .jh-token` | `control_center_scene_page.js` (`barehandsActive()`) |
| `badgeSelector` | `#jarvisHands .jh-badge` | CSS de la scène (décalage de `.sc-status`) |
| `tokenClass`, `ringClass`, `badgeClass`, `styleId`, `hoverClass` | — | surimpression |
| `wakeClass` | `jh-wake` | anneau de progression du réveil en veille (Slice 02) — un seul, il ne suit aucune main en particulier |
| `targetClass` / `targetZoneClass` | `jh-target` / `jh-target-zone` | aperçu de cible (Slice 05) : le cadre visé, puis le **seul** bord ou coin retenu |
| `noteClass` | `jh-note` | ce qui a été **refusé** : geste étouffé pendant une manipulation, avec sa raison |

`isOverlayRoot(el)` est le test que fait `confirmInertCandidate` : la
surimpression des mains reste vivante derrière une boîte de confirmation, sans
quoi on ne pourrait plus y répondre à mains nues.

Les feuilles de style écrivent ces sélecteurs en clair — une feuille ne peut pas
lire le contrat. `test_the_style_sheets_agree_with_the_dom_names_the_contract_owns`
le fait à leur place et tombe si un nom diverge.

## 3. HandFrame (§1, §2)

`createHandFrame({t, source, hands})` → objet gelé
`{schemaVersion, t, source:{width,height,aspect,tracker}, hands:[…]}`.

Chaque main : `createHandObservation({handTrackId, handedness,
handednessConfidence, quality, points, raw})`.

- `handTrackId` est l'identité persistante (la Slice 03 la rendra stable par
  continuité spatiale) ; la latéralité n'est qu'un **indice**, jamais
  l'identité (§2). **`0` est une identité**, c'est même le premier qu'émet un
  traqueur qui numérote ses pistes : seuls `null`, `undefined` et une chaîne
  vide ou blanche valent « absente ».
- `points` porte les rôles de `POINT_ROLES` : `wrist`, `thumbTip`, `indexTip`,
  `middleTip`, `middleMcp`, `ringMcp`, `pinkyMcp`. Un rôle non fourni est
  absent ; le moteur qui en a besoin se déclare indisponible.
- `quality` ∈ [0,1] : 0 main devinée, 1 main franche. Les seuils et
  l'assistance s'y réfèrent, jamais à un score propre au traqueur. Calculée
  par `JarvisBarehandsCore.handQuality` depuis la Slice 03 — voir §3 bis.
- `HAND_QUALITY_FLOOR = 0,25` et `isUsableQuality(value)` — **le seul** endroit
  qui dise à partir d'où une main *compte*. C'est ce que la décision 7
  appelait « une main exploitable » : la Slice 02 a dû l'approximer en « une
  main quelconque », faute de qualité à lire. Le moteur le recopie sous
  `DEFAULTS.qualityFloor` et le test de parité refuse la dérive.
- `raw` garde les points bruts pour le diagnostic et le rejeu (§12). **Aucun
  moteur n'a le droit de les lire.**

Refus (`BareHandsSchemaError`, champ `code`) : `barehands_frame_invalid`,
`barehands_hand_invalid`, `barehands_frame_time_invalid`,
`barehands_hand_track_id_missing`, `barehands_hand_track_id_duplicate`,
`barehands_too_many_hands`, `barehands_point_invalid`.

## 3 bis. Identité, filtrage et mouvement (§2, §3, Slice 03)

Le `HandFrame` de la §3 dit *ce qu'on voit*. Cette section dit **comment on
sait que c'est la même main d'une image à l'autre**, et ce que vaut ce qu'on en
mesure. Implémentation : `jarvis/runtime/control_center_barehands.js`
(`createHandTrackManager`, `createPointerFilter`, `createStillness`,
`handQuality`, `createHandTracker`), couverte par
`tests/unit/test_barehands_tracking_js.py`.

### Identité de piste

La latéralité ne fait pas une identité — le contrat le disait déjà, le moteur
s'en servait quand même comme clé. Un traqueur réétiquette une main vue de
profil, deux mains qui se croisent, une paume qui se retourne : les deux mains
échangeaient alors leur jeton, leur pincement et leur `pointerId` au milieu
d'un geste, sans que rien ne le dise.

L'identité vient de la **continuité spatiale**, mesurée au **centre de la
paume** (milieu poignet ↔ base du majeur) et non au bout de l'index, qui
parcourt plusieurs paumes pendant un pincement — une main qui pince se lirait
comme une main qui saute, c'est-à-dire comme une autre main.

À chaque image :

1. chaque piste prédit sa position (dernière position + vitesse, extrapolation
   bornée à `predictMs`) ;
2. le coût d'un appariement est la distance prédiction ↔ détection **en
   paumes** — invariante à la distance à la caméra, comme le pincement et le
   C — et **rien d'autre** ;
3. la porte (`matchRadiusPalms`) se juge sur cette distance : au-delà, ce n'est
   pas un appariement du tout ;
4. l'attribution retenue minimise la distance **totale**, pas la meilleure
   paire d'abord : au croisement, le glouton prend la paire la plus proche et
   impose la pire à l'autre. Recherche exhaustive, bornée par `MAX_HANDS` ;
   au-delà de quatre détections l'image se refuse (`tracking_failed`) plutôt
   que de laisser une factorielle grandir en silence ;
5. **la latéralité ne départage qu'à distance totale égale.** Elle est la clé
   *secondaire* de l'attribution — à somme d'écarts égale, celle qui compte le
   moins de désaccords d'étiquette gagne ; une étiquette absente d'un côté ou
   de l'autre ne compte ni pour ni contre. Elle ne peut donc rien renverser.
   Jusqu'à la reprise de la Slice 03 elle était une prime (`0,35` paume)
   **soustraite au coût**, et une prime soustraite est une clé déguisée : deux
   étiquettes qui basculent sur la même image — ce que fait MediaPipe quand
   deux mains se recouvrent — faisaient payer l'échange `(d − 0,35) × 2` contre
   `0` pour l'appariement juste, si bien que l'échange gagnait **sous 0,35
   paume de séparation** (≈ 3 cm). Le pincement, la capture et le `pointerId`
   partaient alors à l'autre main, définitivement au-delà de ~330 ms ;
6. **les coûts sont des distances, donc positifs ou nuls**, et c'est ce qui
   rend l'élagage de la recherche légitime : un total partiel minore le total
   final. Avec la prime soustraite il ne le minorait plus, et la recherche
   jetait de vrais optimums (670 sur 300 000 matrices 2×2 tirées au hasard) —
   le même appariement pouvait alors dépendre de l'ordre dans lequel le
   traqueur rend ses mains. Une troisième clé, les écarts triés du plus grand
   au plus petit, départage ce que les deux premières laissent à égalité, pour
   que l'ordre de la liste ne décide jamais.

Les identifiants sont des **entiers à partir de 0** — `0` est une identité, et
c'est le premier qu'émet un traqueur qui numérote ses pistes.

Une piste sans détection survit `lostGraceMs` : un trou d'une image ne coûte
pas l'identité, donc ne casse ni une capture ni un glissement. Elle revient
avec sa continuité retombée, parce qu'on *suppose* que c'est la même main.
La purge se fait **avant** l'appariement, pas après : purger après ne regarde
que les images reçues, et la première image du retour d'un onglet en
arrière-plan retrouverait une piste vieille de dix secondes encore posée là où
la main était — ressuscitée, avec sa capture. Même règle que la Slice 02 : la
grâce se compte contre l'observation, pas contre le nombre d'appels.

La latéralité de la piste, elle, se **vote** (gain `1/qualityWarmupFrames`) :
une image contraire ne retourne pas une étiquette installée, trois d'affilée
oui. Une étiquette absente ne vote pas — l'absence d'indice n'est pas un indice
contraire.

### Filtre adaptatif

`smoothing: 0,45` a disparu. Un coefficient fixe ne peut pas tenir les deux
promesses : bas, il calme le repos et traîne ; haut, il suit le geste et laisse
passer le tremblement. `options()` **refuse** désormais `smoothing`
(`RangeError`) au lieu de l'ignorer, pour qu'un réglage sans effet ne soit pas
indiscernable d'un réglage appliqué.

Le filtre One Euro (Casiez, Roussel & Vogel, CHI 2012 — réimplémenté depuis la
formule publiée, aucune ligne de l'amont, décision 33) fait varier la coupure
avec la vitesse. Mesuré contre l'ancien lissage, sur les deux fronts à la fois :

| | tremblement résiduel au repos (±3 px) | retard à 1 500 px/s |
|---|---|---|
| `smoothing: 0,45` | 1,31 px | 29,3 px |
| One Euro | 0,68 px (**0,52×**) | 9,2 px (**0,31×**) |

Les deux sont assertés dans le **même** test : gagner sur l'un en perdant sur
l'autre n'est pas un progrès, c'est le compromis qu'on refuse.

**La vitesse publiée n'est pas la dérivée interne du filtre.** One Euro mesure
sa dérivée contre sa propre sortie précédente, qui traîne : sur une rampe elle
lit la vitesse *plus* le retard divisé par dt — 1 400 px/s pour une main à 900,
et jusqu'à 40 px/s sur une main immobile qui tremble de trois pixels. C'est un
signal de commande, pas une mesure. `vxPxPerSec` / `vyPxPerSec` sont la dérivée
du **point filtré**, lissée au même `dCutoffHz` : sans biais en régime établi
(899 px/s mesurés pour 900 réels) et déjà débarrassée du tremblement.

#### Temps d'établissement de la vitesse — à lire avant de s'en servir

Le régime établi est exact ; le **transitoire ne l'est pas**, et il est lent.
La vitesse publiée est lissée à `dCutoffHz` = 1 Hz, soit une constante de temps
τ = 1/(2π·1) ≈ **159 ms**. C'est structurel, pas un réglage mal choisi : la même
coupure basse est ce qui empêche le tremblement du repos de se lire comme un
mouvement. Mesuré sur des images de 16 ms, main à 900 px/s :

| Événement | Ce que la vitesse publiée dit |
|---|---|
| arrêt net | `stillness` franchit 0,5 à **~250 ms**, atteint 1 à **~585 ms** |
| arrêt net | `stillMs` ne commence à courir qu'à ce **~585 ms** |
| inversion franche | la vitesse garde le **mauvais signe ~120 ms** |
| inversion franche | elle atteint 90 % de la nouvelle vitesse à **~490 ms** |

Conséquences, à prendre comme des contraintes et non comme des surprises :

- `stillMs` ne peut pas servir à reconnaître une immobilité **plus courte que
  ~600 ms** après un geste franc. Une main qui arrive vite et pince aussitôt se
  lit *en mouvement, `stillMs` = 0* ;
- `stillness` est le seul des deux utilisable dans la demi-seconde qui suit un
  geste, et encore : il vaut 0 pendant ~130 ms puis monte en rampe ;
- la **position** filtrée, elle, ne traîne pas de la même façon : à 900 px/s
  son retard est de l'ordre de 8 px et il se referme en deux ou trois images.
  Un consommateur qui a besoin de savoir « la main a-t-elle bougé » plutôt que
  « à quelle vitesse » doit lire un déplacement (`travelPx`), pas une vitesse.

`test_the_published_velocity_takes_its_time_to_admit_a_stop_or_a_reversal`
épingle ces quatre nombres : ils bornent ce que les Slices 04 à 06 peuvent
décider, et une retouche de `dCutoffHz` les déplace tous.

### Qualité de suivi

`handQuality(landmarks, aspect, continuity)` est le **minimum** de quatre
témoins — pas leur moyenne, qui laisserait trois bons chiffres cacher celui qui
dit que la main sort du cadre :

| Témoin | Ce qu'il lit | Réglage |
|---|---|---|
| échelle | paume minuscule ou dégénérée : les rapports mesurés en paumes n'ont plus de sens | `qualityPalmMin` |
| cadrage | le point utile le plus proche d'un bord de l'image ; une main qui sort du cadre rend des points extrapolés, et rien dans le résultat ne le dit | `qualityEdge` |
| complétude | les 21 points, pas seulement les quatre qu'on lit | `qualityComplete` |
| continuité | une main qui vient d'apparaître ou qui revient d'un trou est une main qu'on *suppose* être la même | `qualityWarmupFrames` |

La bande de cadrage est étroite (4 %) **exprès** : la marge de `toScreen`
(12 %) existe pour qu'on puisse viser le bord de l'écran, et une qualité qui
s'effondrerait là endormirait une session en plein usage — une panne pire que
celle qu'elle corrige.

Le score de latéralité du traqueur n'y entre **pas** : il répond à « suis-je
sûr que c'est une main *gauche* », pas à « suis-je sûr que c'est une main ».

**Ce que la qualité change, et ce qu'elle ne change pas.** Le minuteur de la
décision 7 ne se réarme plus que sur une main au-dessus du plancher : la
Slice 02 avait noté cette approximation, elle est fermée. Les clics et le
survol, eux, ne sont **pas** encore filtrés par la qualité — l'intention
appartient aux Slices 04 et 05, qui liront `quality` et `stillMs` pour décider.

**Le guetteur de `SLEEP` lit la même qualité que le minuteur d'ACTIVE**, et
c'est une reprise : il ne lisait longtemps que la présence des points. La
décision 7 était donc fermée d'un côté et rouverte de l'autre, et une main que
l'interaction refuse pouvait la **démarrer** — cycle mesuré sur une main de
qualité 0,125 tenant un C à 0,93 : `active` → 30 s → `sleep:idle_sleep` →
réveil une seconde plus tard → sans fin, chaque tour détruisant toutes les
identités, réallouant les fentes de pointeur et émettant deux pastilles. Le
budget d'images (§1) ne bouge pas pour autant : une inférence par
`WAKE_INTERVAL_MS`, plus une mesure de qualité qui ne coûte qu'une boucle sur
les points déjà rendus. En veille la **continuité vaut 1** — aucune piste ne
tourne, il n'y a pas d'identité à mettre en doute, et la seconde de maintien du
C est le témoin de continuité du guetteur. Une main refusée ne dessine **pas
d'anneau** depuis la décision 46 (§ 17) : sa posture ne compte pas, donc elle ne
peut pas promettre un réveil ; la pastille reste « MAINS · VEILLE ».

Et le changement se **voit** : un jeton **dessiné** (main qui vise ou qui pince,
décision 46) dont la qualité passe sous le plancher se fait pâle et pointillé,
et la pastille compte les mains crues à part (« MAINS · 1/2 »). Sans
cela, l'utilisateur verrait son jeton, se croirait suivi, et la session
s'endormirait sous ses yeux sans explication.

### `createMotionSample({handTrackId, rawX, rawY, x, y, vxPxPerSec, vyPxPerSec, speedPxPerSec, stillness, stillMs, quality, t})`

→ objet gelé `{schemaVersion, kind:'motion', …}`. La forme nommée que les
Slices 04 à 06 liront, plutôt que dix champs libres — `INTERACTION` a montré ce
que coûte un nom sans forme.

- **Deux positions, pas une.** `rawX`/`rawY` est le point tel que le traqueur
  l'a rendu, `x`/`y` le point **filtré**. Les deux sont nécessaires : la
  calibration mesure le tremblement sur leur écart (`jitterPx`, §10) et le banc
  de rejeu (§12) compare l'erreur de l'un à l'erreur de l'autre. Un filtre dont
  on ne voit que la sortie ne se règle pas.
- `x`/`y` n'est jamais le point de visée que le jeton reporte pendant un
  pincement : cet échantillon décrit la main, pas l'affichage.
- **Unités** : positions en **pixels de la fenêtre** (comme `clientX`) ; les
  vitesses portent la leur dans leur nom.
- `stillness` 1 = main posée, 0 = main qui file ; `stillMs` dit **depuis
  quand**. C'est la durée, et non l'instantané, qui distingue un clic d'un
  début de glissement : une vitesse passe sous le seuil une image au milieu
  d'un geste franc.
- Refus : `barehands_motion_invalid`, `barehands_hand_track_id_missing`,
  `barehands_motion_position_missing` — une position absente ne se remplace pas
  par (0,0), le coin de l'écran étant un endroit plausible où une immobilité
  mesurée serait indiscernable d'une vraie.

### Réglages du moteur (Slice 03)

Ils vivent dans `JarvisBarehandsCore.DEFAULTS`, pas dans le contrat : seul le
plancher de qualité est partagé. Ils sont épinglés par
`test_the_controller_states_and_timings_still_match_the_contract` pour la même
raison que `WAKE_INTERVAL_MS` — un défaut que personne n'affirme se mute sans
rien faire tomber. **Changer l'un d'eux, c'est le reporter ici.**

| Réglage | Défaut | Rôle |
|---|---|---|
| `minCutoffHz` | 1,2 | coupure au repos : plus bas = plus calme |
| `betaCutoff` | 0,012 | gain de réactivité : plus haut = moins de retard |
| `dCutoffHz` | 1 | coupure de l'estimation de vitesse |
| `filterResetMs` | 400 | trou au-delà duquel le filtre repart au lieu de croire la vitesse |
| `stillSpeedPx` | 28 | px/s sous lesquels la main est posée |
| `moveSpeedPx` | 420 | px/s au-dessus desquels elle file franchement |
| `matchRadiusPalms` | 1,6 | porte d'appariement, en paumes |
| `predictMs` | 120 | extrapolation bornée de la vitesse d'une piste |
| `trackVelocityBlend` | 0,5 | lissage de cette vitesse |
| `qualityFloor` | 0,25 | recopie de `HAND_QUALITY_FLOOR` |
| `qualityEdge` | 0,04 | bande d'image où le cadrage se dégrade |
| `qualityPalmMin` | 0,06 | paume minimale crédible |
| `qualityComplete` | 0,6 | fraction de points finis en dessous de laquelle la main est devinée |
| `qualityWarmupFrames` | 3 | images consécutives avant qu'une piste soit installée |

**Le jeton pendant un pincement : reporté, plus gelé.** Le point d'affichage
(`x`/`y` du jeton) se détachait du bout de l'index dès l'approche — il le faut,
l'index parcourt un demi-palme rien qu'en se refermant — mais il se **gelait**
jusqu'au relâchement. Le clic tombait bien ; tout ce qui dure plus qu'un clic
mentait à l'écran. Une main qui emportait un cadre laissait son curseur planté à
l'endroit de la prise, puis celui-ci sautait au relâchement, là où le doigt
venait de rouvrir — cent pixels et plus, lus par l'utilisateur comme « la
fenêtre ne se pose pas où je l'ai lâchée ».

Le jeton vaut donc `ancre + (paume − paume à l'ancrage)` : le même vecteur que
celui que la Slice 06 applique au cadre (`manipulate`, ancres reconstruites sur
les paumes), pris sur la paume **brute**, comme celle que le moteur reçoit. Le
curseur et ce qu'il tient ne se décollent plus, et une main immobile ne bouge
toujours pas d'un pixel — une paume ne se referme pas.

Et l'**ancre est le dernier point visé avant que les doigts ne commencent à se
refermer**, pas le premier que le détecteur appelle `pinching` : à cet
instant-là, l'index est déjà à mi-chemin du pouce. « Avant la fermeture » se lit
sur le rapport de pincement lui-même — tant qu'il ne descend pas (à
`AIM_SETTLE_RATIO`, 0,02 paume, près, pour le tremblement), la main pointe et le
point de visée se met à jour. La boucle se referme ainsi d'elle-même : départ et
arrivée sont la même posture de doigt, donc il n'y a plus rien à rattraper au
relâchement. Une main vue **déjà** en train de pincer n'a pas de point de visée
d'avant et garde le comportement antérieur, le seul disponible.

`lostGraceMs` (250, antérieur à cette Slice) est devenu la **grâce
d'identité** : c'est lui, et lui seul, qui décide combien de temps une main
perdue reste la même main. L'état par main (pincement, filtre, ancre) vit
exactement aussi longtemps que son identité — une seule horloge au lieu de deux
qui se répondaient à quelques millisecondes près.

C'est **la Slice 08** qui calibre ces nombres, et
`window.JarvisBarehands.diagnostics()` est ce qu'elle lira : les traits du
dernier instant, par main, sous la forme de `createMotionSample`.

## 4. Gestes (§4, décision 5)

`GESTURE` = `c_pose` | `open_palm` | `fist` | `double_close` | `clap`.
`GESTURE_PHASE` = `start` | `hold` | `end` | `cancel`.
`GESTURE_SCOPE` = `global` | `hand` (liste : `GESTURE_SCOPES`) — un geste
global ne vole pas la main à une manipulation capturée.

`createGestureEvent({gesture, phase, scope, handTrackId, t, progress,
confidence})`. Refus : `barehands_gesture_unknown`,
`barehands_gesture_phase_unknown`, `barehands_gesture_scope_unknown`,
`barehands_hand_track_id_missing`.

`scope` absent vaut `global` ; `scope` **inconnu** se refuse, parce que le
repli silencieux était le plus dangereux des deux : `'Hand'` (majuscule) se
lisait `global`, et le geste volait la main à une manipulation en cours.

### Le moteur (Slice 04)

`JarvisBarehandsCore.createGestureEngine(options)` — logique pure, horloge
injectée, aucun DOM. Une image entre
(`{hands:[{handTrackId, landmarks}], now, aspect, captured}`), trois listes
sortent : `events`, `suppressed` et `postures`. Les **liaisons** geste → effet
n'y sont pas : elles appartiennent aux Slices 05 et 06, et c'est ce qui les
garde découplées de la reconnaissance.

La posture en C n'est pas réimplantée : le moteur appelle `cPoseScore`, la
mesure de la Slice 02, avec sa bande effective et son balayage. Une seconde
lecture aurait fait deux jeux de seuils, et la Slice 08 n'aurait pas su lequel
calibrer.

| Geste | Ce qui le distingue | Phases émises |
|---|---|---|
| `c_pose` | `cPoseScore` : écart pouce-index dans la bande, index tendu | `hold` (progression), `start`, `end`, `cancel` |
| `open_palm` | les quatre doigts **tendus** et le pouce au-delà de `wakeGapMax` | idem |
| `fist` | les quatre doigts **repliés** (le pouce n'y entre pas) | idem |
| `double_close` | deux `fist:start` dans `doubleCloseMs` | `end` |
| `clap` | deux paumes à moins de `clapPalms`, **en rapprochement** à `clapSpeedPalms` | `end` |

Trois propriétés qui ne sont pas des réglages heureux mais des exclusions par
construction :

- **poing contre main ouverte** : l'un veut l'extension nulle, l'autre
  l'extension pleine ;
- **C contre main ouverte** : `wakeGapMax` est, par sa propre définition
  (Slice 02), « l'écart où le score du C tombe à zéro côté main ouverte ». La
  main ouverte le relit comme plancher, donc les deux ne peuvent pas être vraies
  ensemble sans qu'un seul nombre bouge ;
- **une main qui pince n'est aucune posture** : si l'un des deux canaux passe
  sous `releaseRatio`, `open_palm` vaut 0, et `c_pose` descend en **rampe** vers
  0 entre `releaseRatio` et `pressRatio` — zéro sous `pressRatio`, c'est-à-dire
  au seuil où le contact entre réellement. C'était un `return 0` sec au-dessus
  de `releaseRatio`, la seule frontière non adoucie du fichier : une main dont
  le pouce passe près du majeur sans rien pincer clignotait 1 ↔ 0 sur le
  tremblement du traqueur, n'aboutissait jamais au maintien d'une seconde, et
  ne disait pas pourquoi. Mesuré sur 1 152 poses en C géométriquement valides,
  la falaise en annulait **167** (un C qui s'ouvre vers le bas) ; la rampe en
  rend 45 au-dessus du seuil de maintien et donne aux 122 autres un score
  gradué. Un pincement secondaire franc reste exactement à 0. Le canal primaire
  était
  déjà couvert par construction (`wakeGapMin` > `releaseRatio`, Slice 02) ; le
  **secondaire ne l'était pas**, et il ne pouvait pas l'être — il pousse le
  pouce *de côté*, pas vers l'index. Mesuré : un clic droit franc laisse l'écart
  pouce-index à 0,72 paume, en plein milieu de la bande du C, donc **un clic
  droit tenu une seconde réveillait la veille** ; le même avec l'index écarté a
  quatre doigts tendus et le pouce au large, c'est-à-dire une main ouverte. La
  garantie est maintenant dite, et `cPoseScore` la porte lui-même pour que le
  guetteur de veille en profite aussi.

Les scores sont des **rampes**, jamais des seuils nus : un doigt à moitié plié
donne un score moyen, donc une posture qui n'aboutit pas, plutôt qu'un geste qui
clignote. `postureHoldMs` finit le travail, et — troisième application de la
leçon de la reprise de la Slice 02 — **le temps non observé ne compte jamais** :
une posture qui apparaît ne crédite pas le temps passé sans elle, et un trou plus
long que `lostGraceMs` la fait recommencer. Une image malformée est **sautée**,
jamais lue comme un relâchement.

### Arbitrage : `GESTURE_RULES`

L'architecture §4 exige qu'« un geste global ne vole pas la main à une
manipulation capturée, **sauf autorisation explicite** ». La table est dans le
contrat — moteur, retour visuel et liaisons doivent lire la même — et se consulte
par `gestureScope(gesture)`, `gestureAllowedDuringCapture(gesture)` et
`isGestureSuppressed(gesture, handTrackId, captured)`.

| Geste | Portée | Permis pendant une capture |
|---|---|---|
| `c_pose` | `hand` | non |
| `open_palm` | `global` | **oui** |
| `fist` | `hand` | non |
| `double_close` | `hand` | non |
| `clap` | `global` | non |

- `global` se tait dès que **n'importe quelle** main tient une capture ;
- `hand` se tait quand **cette** main en tient une, et reste permis pendant que
  l'autre manipule (décision 12 : deux mains indépendantes).

La seule autorisation accordée est la **main ouverte**, et ce n'est pas un cas
d'école : une manipulation qu'on ne peut pas abandonner est un piège, et le geste
universel pour lâcher doit fonctionner exactement quand quelque chose est tenu.
Ouvrir la porte à un autre geste est une décision produit, pas un réglage.

L'arbitrage se décide **à la publication**, pas à la reconnaissance : la posture
garde sa progression pendant la capture, sinon relâcher ferait réapparaître un
geste à moitié construit. Ce qui est étouffé part dans `suppressed` avec sa
raison (`capture_active`) plutôt que de disparaître : un geste qui s'évanouit
sans trace est indiscernable d'un geste non reconnu, et c'est la première
question qu'on se posera.

Depuis la Slice 05, cette raison **arrive à l'écran** : la surimpression écrit
« GESTE IGNORÉ · une main manipule » sous la pastille (`DOM.noteClass`), et une
raison inconnue s'y affiche telle quelle plutôt que d'être remplacée par une
phrase générique — ce nom est la seule information que cette ligne transporte.

**L'arbitrage ne s'applique qu'aux phases qui demandent d'agir.** `start` et
`hold` sont des demandes : les étouffer ne coûte que l'action qui n'a pas eu
lieu. `end` et `cancel` **rendent** quelque chose sur quoi le consommateur a
déjà agi : les étouffer le laisse accroché pour toujours. Mesuré avant
correction : un poing annoncé alors que rien n'était capturé, puis une capture
prise, puis la main ouverte → `fist:end` étouffé et plus rien ensuite ; sur une
perte de main, `fist:cancel` étouffé **et** l'état de la main effacé dans la
foulée, si bien que plus rien ne pouvait corriger. `isGestureSuppressed` ne
connaît pas les phases : elle répond pour `start`/`hold`, et pour la fin des
deux gestes **ponctuels** (`clap`, `double_close`), qui n'ont que celle-là et
dont elle *est* la demande.

> **Invariant.** Tout `start` publié reçoit **exactement une** phase terminale
> (`end` ou `cancel`), et aucune phase terminale n'arrive sans `start`. La
> seconde moitié n'est pas décorative : un `start` étouffé produisait tout de
> même un `end`, et un consommateur qui apparie les deux croyait relâcher ce
> qu'il n'avait jamais pris.

Un geste sans règle dans la table ne lève pas dans la boucle d'images — ce
serait `tracking_failed`, caméra rendue, pour un nom manquant. Il retombe sur
la règle la plus **silencieuse** : portée `global`, aucune autorisation pendant
une capture, donc il ne peut jamais voler la main à une manipulation. Le
contrat, lui, refuse un geste inconnu (`barehands_gesture_unknown`) : c'est la
bonne réponse hors de la boucle, là où le refus se lit.

`captured` est la couture de la **Slice 06**, qui possède les captures ; vide
tant qu'elles n'existent pas, donc rien n'est étouffé aujourd'hui.

## 5. Intention de pincement (§5, décisions 20-22)

Le pincement est un **flux de contact**, pas une commande de clic. La durée et
le déplacement pendant le contact décident clic, glissement ou défilement. Le
clic droit est un canal, jamais un appui long (décision 22).

- `PINCH_CHANNEL` = `primary` (pouce + index, décision 20) | `secondary`
  (pouce + majeur, décision 21). Doigts dans `PINCH_FINGERS`, en rôles de
  points, jamais en indices de traqueur.
- `PINCH_PHASE` = `approach` | `down` | `move` | `up` | `cancel`.
- `createPinchEvent({channel, phase, handTrackId, slot, x, y, t, progress,
  confidence})` calcule `pointerId` depuis `slot`. `x` / `y` sont des
  **pixels de la fenêtre**, comme `clientX` / `clientY` — jamais des unités de
  scène. Ils sont **requis** pour `approach`, `down`, `move` et `up` ; seul
  `cancel` n'a rien à viser. Sans eux, un clic partait en (0,0), le coin de
  l'écran, où il y a toujours quelque chose à cliquer. Refus :
  `barehands_pinch_channel_unknown`, `barehands_pinch_phase_unknown`,
  `barehands_hand_track_id_missing`, `barehands_pinch_position_missing`,
  `barehands_slot_out_of_range`.
- `PINCH_INTENT` = `undecided` | `click` | `drag`, porté par l'événement avec
  `travelPx` et `durationMs`. Une intention **inconnue** se refuse
  (`barehands_pinch_intent_unknown`) ; absente, elle vaut `undecided` — jamais
  `click`, qui est une conclusion, pas un défaut. Le clic droit n'y est pas :
  c'est un **canal**, décidé par le doigt (décision 22). Le défilement non plus :
  il dépend de la cible, que la Slice 05 résout et que la Slice 06 consomme — ce
  contrat fournit les ingrédients, pas la conclusion.

### Le moteur (Slice 04)

`JarvisBarehandsCore.createPinchIntentEngine(options)`, deux canaux par main
(`createPinchChannel`), logique pure. Entrée :
`{hands:[{handTrackId, landmarks, worldLandmarks, x, y, palmX, palmY, anchorX,
anchorY, stillness, quality}], now, aspect}` — `worldLandmarks` (les points 3D de
MediaPipe, en mètres) est facultatif.

**Faux contacts devant le visage ou le torse.** Le suivi de la main y reste bon,
mais les bouts de doigt y mentent : le rapport image se lit sur une
**projection**, et une information *présente mais fausse* était crue là où une
information *absente* était déjà traitée avec prudence. Trois règles :

- **Relâchement confirmé.** Un contact tenu ne tombe plus sur une seule image au
  dessus de `releaseRatio` : il faut `releaseFrames` (2) observations d'affilée
  couvrant `releaseMs` (60 ms). Durée, déplacement et immobilité du geste sont
  lus à la **première** image ouverte : la confirmation n'allonge pas le contact
  et ne change pas le verdict clic/glissement. Elle ne déplace pas non plus le
  cadre tenu (22/09/2026) : le canal publie `releasing` dans ses contacts, et le
  moteur d'interaction garde, pour la main qui s'ouvre, la paume de sa dernière
  image **pincée** — la main qui s'ouvre et se retire n'emporte plus le cadre à
  côté de là où on l'a vu en lâchant. Si le pincement revient, la main reprend
  là où elle est.
- **Relâchement relatif** (`releaseDeltaRatio`, 0,15 — 25/09/2026). `releaseRatio`
  seul exigeait ~4 cm d'écart pouce-index sur une paume de 9 cm, et bien plus
  face à la caméra, où l'écart se raccourcit en profondeur : « je relâche de
  plusieurs centimètres, ça n'est pas pris en compte ». Un contact tenu se
  relâche donc **aussi** dès que les doigts se sont rouverts de
  `releaseDeltaRatio` paume depuis le pincement le plus serré qu'il a connu
  (~1,4 cm), sous la même confirmation (`releaseFrames`, `releaseMs`). Symétrique
  à la reprise : après un tel relâchement, un nouveau contact exige de refermer
  d'autant depuis l'ouverture la plus large, sinon un doigt posé entre les deux
  seuils cliquerait en boucle. `options()` refuse une valeur nulle ou négative
  (`RangeError`) : à zéro, le moindre tremblement d'un doigt pincé relâcherait.
  Lu par `createContactState`, donc par les deux canaux.
  **Sauf pendant un glissement lancé** (29/09/2026, calibration 6A : « quand je
  vais trop vite, ça lâche le cadre »). Tant que le contact tenu a l'intention
  `drag` et que la main n'est pas posée (immobilité publiée sous
  `clickStillnessMin`), seul `releaseRatio` le relâche : une main qui file
  brouille ses bouts de doigts et fait remonter le rapport de quelques centièmes
  sans que rien ne s'ouvre. Un relâchement franc (doigts au-delà de
  `releaseRatio`) lâche toujours en plein vol ; le relâchement relatif revient
  dès que la main se pose.
- **Doute gelé.** Pendant un contact, une image dont la qualité de suivi passe
  sous le plancher ne vaut ni pour ni contre le relâchement — dans la limite de
  `releaseDoubtMaxMs` (400 ms) de doute continu, au-delà de laquelle les
  observations comptent de nouveau.
- **Veto de profondeur.** Quand `worldLandmarks` est fourni, le même rapport relu
  en 3D (`worldPinchRatioFor`) au-dessus de `worldVetoRatio` (0,5 — une
  demi-paume, ~4 cm) empêche un contact de **commencer**. Veto seulement, à
  l'entrée seulement : la profondeur est elle-même estimée. `0` le coupe.
  Réglage d'usine à confirmer sur des traces réelles (`primaryWorldRatio`).

**Ce qui sépare les deux canaux n'est pas un seuil, c'est une marge.** Les deux
se mesurent pareil — du pouce à un bout de doigt, rapporté à la paume — et
partagent donc `pressRatio` / `releaseRatio`. Une main qui se **ferme
entièrement** rapproche le pouce de l'index *et* du majeur : les deux rapports
tombent ensemble sous le seuil, et un moteur qui regarderait chaque canal
isolément lirait un clic droit dans un poing. La **confiance** d'un canal est
donc l'écart qui le sépare de l'autre (`ramp(autre − sien, 0,
pinchMarginRatio)`), nulle quand les deux se valent, et il faut
`pinchConfidenceMin` pour descendre en contact.

**Mais la marge ne peut pas porter cela toute seule**, et la mesure l'a dit :
avec `pinchMarginRatio` à 0,18 le poing du dépôt n'était écarté que de **0,02
paume**, un poing un peu moins serré passait, et le poing le plus courant — le
pouce replié *en travers* de la paume, sans toucher l'index — produisait un
clic droit de confiance **1,0**. Le même nombre, tiré dans l'autre sens,
bloquait un pincement primaire légitime dès que le majeur suivait l'index à
moins de 8°. Deux contraintes contradictoires sur une seule constante.

La fermeture de main entière est donc lue par un **second témoin** :
`handClosure(landmarks, aspect)` = `1 − max(extension des quatre doigts)`, la
même mesure et les mêmes deux constantes (`fingerCurledPalms`,
`fingerExtendedPalms`) que le score `fist` du vocabulaire des gestes — un poing
*est* « tous les doigts repliés », ce n'est pas une coïncidence de seuils. La
confiance est multipliée par `1 − handClosure`.

> **Garantie.** Quatre doigts à `fingerCurledPalms` (1,15 paume du poignet) ou
> en deçà ⇒ confiance **exactement** nulle sur les deux canaux, quelles que
> soient la marge et les deux distances. **Marge :** mesurée à 1,000 sur toute
> la famille des poings (doigts à 0,7 / 0,8 / 0,9 paume, pouce sur l'index comme
> replié en travers) et 0,000 sur tous les pincements francs et sur le C — pleine
> échelle, là où la marge seule offrait 0,02 paume. Un poing devrait lever un
> doigt de 0,9 à plus de 1,15 paume (~22 mm) avant de seulement commencer à
> compter. Et cela ne coûte rien à un vrai pincement : il lui reste au moins un
> doigt tendu.

Libérée de la fermeture, `pinchMarginRatio` ne répond plus qu'à sa vraie
question — **de quel doigt s'agit-il** — et descend à 0,12, soit 0,06 paume
d'écart exigé (~5 mm sur une paume de 90 mm) : au-dessus du tremblement d'un
bout de doigt, en dessous de l'écart qu'un pincement délibéré produit. Sur le
balayage « le majeur suit l'index », tout est admis jusqu'à 3° de séparation,
contre 8° avant.

**Une image malformée se saute par canal, pas par image.** Les deux canaux ne
lisent pas le même bout de doigt (`INDEX_TIP` pour le primaire, `MIDDLE_TIP`
pour le secondaire) : n'en perdre qu'un laissait l'image passer et donnait
`null` au canal aveugle — ce qui faisait retomber son hystérésis à `open` et
**émettait un `up`**. Mesuré : pendant un clic droit, perdre `MIDDLE_TIP` une
seule image produisait `secondary:up intent=click`, or c'est le point le plus
probablement occulté d'un pincement pouce-majeur, le pouce étant devant. Un
canal dont le rapport ne se lit pas ne reçoit rien : son état, son intention et
son contact traversent l'image intacts. `contacts` le publie avec
`ratio: null`.

Un contact ne **commence** ni sur une main que le suivi ne croit pas
(`usableQuality`, décision 7) ni sur une fermeture de main entière. Un contact
**en cours** ne s'interrompt pas pour une note qui baisse : une main qui sort à
moitié du cadre au milieu d'un glissement doit pouvoir le finir. Il ne se termine
que par un relâchement ou par la perte de la main — et la perte donne un
`cancel`, jamais un `up`, sans quoi l'arrêt déclencherait l'action qu'il vient
d'interrompre.

**Quel point porte l'événement** : `approach` et `down` visent l'**ancre** (la
cible ne glisse pas sous les doigts au moment de cliquer) ; `move` et `up`
suivent la position **filtrée** (un glissement resté sur l'ancre ne déplacerait
rien).

**Et quel point mesure le déplacement : ni l'un ni l'autre.** `travelPx` se lit
sur `palmX`/`palmY`, le **centre de la paume** en pixels de la fenêtre. Il se
lisait sur le bout de l'index — c'est-à-dire sur le doigt qui *fait* le
pincement primaire, qui parcourt un demi-palme en se refermant sans que la main
ait bougé. Mesuré de bout en bout, main parfaitement immobile, en 1920×1080 :
un pincement textbook marquait **39,4 px** contre un `dragSlopPx` de 26, et
`dragSlopPx` latche `drag` sans retour — `intent: click` était **inatteignable
pour une vraie main**, quelle que soit la taille de la paume, dès que l'index
faisait la moitié de la fermeture. C'est le défaut que la Slice 03 a corrigé une
couche plus haut, dans les mêmes termes : elle ancre l'identité sur le centre de
la paume « parce que l'index parcourt plusieurs paumes pendant un pincement ».
Ici il se lisait comme une main qui glisse, là comme une main qui saute — même
repère, même raison. Le jeton, lui, continue de suivre l'index : c'est ce que
l'utilisateur vise.

Sur le même pincement, le même de bout en bout : `travelPx` 0 à 8,7 px selon la
taille de la paume, `intent: click`. Le détecteur hérité (`createPinchDetector`)
mesure toujours l'entrée du contact, mais ne livre plus de clic (voir « La
compatibilité DOM »).

`palmX`/`palmY` absents, le moteur retombe sur `x`/`y` : un déplacement
**sur-évalué**, donc un faux `drag`, jamais un faux `click`. Le sens de l'erreur
reste le bon.

**Clic contre glissement** (décision 22), sur les traits que la Slice 03 publie —
jamais sur une dérivée recalculée, la dérivée interne du filtre One Euro lisant
40 px/s sur une main immobile :

- `drag` se tranche **en cours de route**, dès que le déplacement maximal depuis
  la descente franchit `dragSlopPx` : une main qui revient d'où elle est venue a
  tout de même glissé ;
- `click` ne se tranche qu'au **relâchement**, et demande les trois :
  `durationMs ≤ clickMaxMs`, `travelPx ≤ clickSlopPx` et
  `stillness ≥ clickStillnessMin`. Sans le troisième, un geste franc dont le
  pincement se ferme une image au passage se lirait comme un clic.

**Ce que le temps d'établissement de la vitesse coûte au clic.**
`stillness ≥ 0,5` veut dire « vitesse publiée ≤ 224 px/s », et après une
approche à 900 px/s cette vitesse-là met **~250 ms** à retomber sous 224
(§ Temps d'établissement). Donc, mesuré :

| Contact après une approche franche | Verdict |
|---|---|
| relâché moins de ~250 ms après l'arrêt de la main | **`drag`**, même avec 0 px de déplacement |
| relâché entre ~250 ms et `clickMaxMs` après la descente | `click` |

Cette fenêtre est la **seule** contrainte qui reste sur le clic. Elle ne
s'applique qu'après une approche franche : une main déjà posée a `stillness` à 1
et clique en 144 ms, mesuré de bout en bout. Le déplacement, lui, ne bloque plus
rien depuis qu'il se lit sur la paume (§ *Quel point mesure le déplacement*) —
il valait 39,4 px pour 26 autorisés sur une main strictement immobile, et
c'était lui, et non `stillness`, qui rendait le clic inatteignable.

Un clic délibéré **reste possible** — la fenêtre `[~250 ms, 400 ms]` n'est pas
vide — mais un *tapotement* immédiat après un geste rapide est lu comme un
glissement. C'est un faux `drag`, jamais un faux `click` : le sens de l'erreur
est le bon, l'utilisateur voit « rien ne s'est passé » plutôt qu'un clic qu'il
n'a pas demandé. `clickStillnessMin` est le seul nombre qui déplace cette
frontière, et la Slice 08 le calibre devant une caméra réelle : le baisser
élargit la fenêtre du clic et rapproche du faux clic sur un geste franc.

### Réglages du moteur (Slice 04)

Mêmes règles que ceux de la Slice 03 : ils vivent dans
`JarvisBarehandsCore.DEFAULTS`, ils sont épinglés par
`test_the_controller_states_and_timings_still_match_the_contract`, et **changer
l'un d'eux, c'est le reporter ici**.

| Réglage | Défaut | Rôle |
|---|---|---|
| `pinchMarginRatio` | 0,12 | écart entre les deux canaux qui donne la pleine confiance |
| `pinchConfidenceMin` | 0,5 | confiance exigée pour descendre en contact |
| `clickMaxMs` | 400 | au-delà, un contact n'est plus un clic |
| `clickSlopPx` | 12 | déplacement toléré dans un clic |
| `dragSlopPx` | 26 | au-delà, le contact **est** un glissement |
| `clickStillnessMin` | 0,5 | immobilité exigée au relâchement pour conclure à un clic |
| `fingerCurledPalms` | 1,15 | portée en dessous de laquelle un doigt est replié |
| `fingerExtendedPalms` | 1,6 | portée au-dessus de laquelle il est tendu |
| `postureScore` | 0,7 | score minimal pour qu'une posture compte |
| `postureHoldMs` | 250 | durée tenue avant qu'une posture s'annonce |
| `doubleCloseMs` | 600 | écart maximal entre deux fermetures d'un double |
| `clapPalms` | 1,4 | distance des deux centres de paume, en paumes |
| `clapSpeedPalms` | 2,5 | vitesse de rapprochement exigée (paumes/s) |
| `gestureCooldownMs` | 500 | anti-rebond des gestes discrets |

Deux d'entre eux ne sont pas libres, et **les deux se refusent à la
construction** (`RangeError`) : `fingerCurledPalms < fingerExtendedPalms`
(quatrième invariant de paire d'`options()`) et `clickSlopPx <= dragSlopPx`
(cinquième). Le second ne faisait que s'écrire ici : `clickSlopPx` au-dessus de
`dragSlopPx` est **silencieusement tronqué**, puisque le contact est déjà `drag`
quand le test du clic s'exécute — `createPinchIntentEngine({clickSlopPx: 100})`
était accepté et ne changeait rien. C'est la **troisième** apparition de cette
classe de défaut sur cette tâche, après `smoothing` et
`wakeIntervalMs`/`wakeGraceMs` ; l'égalité reste permise, elle ne tronque rien.
La **Slice 08** calibre ces nombres ; `window.JarvisBarehands.gestures()` et
`.pinch()` sont ce qu'elle lira.

## 6. Cible et régions (§6, décisions 3, 8, 9, 16, 23)

`REGION` = `body` | `edge` | `corner`. `EDGE` = `top`/`right`/`bottom`/`left`,
`CORNER` = `top_left`/`top_right`/`bottom_right`/`bottom_left`.

Une zone tient un ou deux **côtés** du cadre (`ZONE_SIDES`) et chaque côté
contraint un axe (`SIDE_AXIS`). Raisonner en côtés, et non en axes, est ce qui
rend les décisions 16 et 17 décidables. `zoneSides(zone)` / `zoneAxes(zone)`.

`pickRegion(candidates)` choisit la meilleure candidate sur trois critères,
dans cet ordre :

1. **actionnable d'abord** (décision 3). Une candidate non actionnable
   n'appelle aucun retour visuel : c'est une obligation du **consommateur**,
   que le contrat ne peut pas tenir à sa place — il l'aide en classant ces
   candidates derrière. Les laisser gagner, c'est ne plus rien afficher là où
   il y avait quelque chose à montrer. Côté Slice 05, cette obligation est
   désormais une **porte** et non un classement : le résolveur écarte la
   candidate non actionnable, `targets()` ne la publie donc pas, et l'aperçu la
   refuse aussi. Le classement reste ici pour tout autre appelant de
   `pickRegion`, mais plus rien de non actionnable ne l'atteint par ce chemin.
2. **priorité de région** : coin > bord > corps (`REGION_PRIORITY` = 3/2/1,
   `regionPriority`). Une région hors table vaut 0 et **n'est pas une
   candidate** : `pickRegion` la saute.
3. **la plus proche** (`distancePx`). À distance égale, la première citée
   gagne encore.

`createTargetCandidate({objectId, kind, region, zone, boundsPx, actionable,
representation, distancePx})` → ajoute `axes`. `objectId` est l'identité de la
scène (`data-object-id`) ; aucun élément DOM ne traverse ce contrat.

Elle n'ajoute **pas** de `feedback`, et c'est structurel : le rôle de couleur
dépend du canal (décision 23), qu'une candidate ne porte pas — le canal
appartient à la main, pas à la partie du cadre qu'elle vise. Le champ a existé,
avec la valeur `region === body ? body : zone`, c'est-à-dire une seconde règle
aveugle au canal qui rendait « jaune » là où l'écran affichait « rouge ». Qui
dessine appelle `feedbackRole(region, channel)`.

**Unités.** `boundsPx` et `distancePx` sont en **pixels de la fenêtre**, comme
`clientX` / `clientY` — jamais en unités de scène (±160 × ±90, qui vivent dans
`control_center_scene_interact.js`). Le suffixe est dans le nom pour qu'une
confusion se voie à la lecture, au lieu de se déboguer comme un défaut de
géométrie dans le mauvais module.

`boundsPx` est le cadre de l'**objet entier**, pas celui de la zone : la zone
est entièrement décrite par `region` + `zone`, et sa bande se redérive de ce
cadre (`JarvisBarehandsCore.targetBand`). Deux rectangles pour une même chose
auraient divergé.

`hasManipulationZones(representation)` : seules `capsule` et `window` ont des
zones (décision D3 de la Slice 00) ; `point` et `signal` restent
déplaçables seulement.

Retour visuel (décision 23) par **rôle**, la valeur vivant dans le thème :

| Rôle | Variable CSS | Repli | Sens |
|---|---|---|---|
| `body` | `--bh-feedback-body` | `#6ee7ff` | corps / normal (bleu) |
| `zone` | `--bh-feedback-zone` | `#ffd166` | zone de manipulation (jaune) |
| `secondary` | `--bh-feedback-secondary` | `#ff5d73` | clic droit (rouge) |

`feedbackRole(region, channel)` est la décision 23 entière en une ligne, et
c'est le **canal** qui passe devant la région : un coin visé au pouce-majeur est
rouge, pas jaune, parce que « clic droit » est une intention et non une partie
du cadre. Canal absent = `primary` (règle d'absence) ; canal ou région inconnus
se refusent — une couleur inventée dirait à l'utilisateur qu'il va faire autre
chose que ce qu'il fait.

C'est la **seule** source de la décision 23. `createTargetCandidate` en a porté
une seconde copie, aveugle au canal ; la documentation la désignait comme « le
cas primaire » de `feedbackRole`, ce qui était impossible à tenir puisque la
fabrique ne reçoit pas de canal. Seule la réécriture du champ par l'adaptateur
rendait `targets()` juste ; un consommateur passant par la fabrique — le point
d'entrée documenté — obtenait du jaune pendant que l'écran affichait du rouge.
Le champ est retiré, et l'aperçu redemande le rôle au contrat plutôt que de
retomber sur « bleu » quand il manque.

### Le résolveur (Slice 05)

`JarvisBarehandsCore.createTargetResolver(options)` — logique pure, aucun DOM.
La moitié navigateur (collecte des candidates et dessin) vit dans le **nouveau
module de page** `jarvis/runtime/control_center_barehands_target.js`
(`window.JarvisBarehandsTarget`), inséré **entre** les contrats et le pointeur :

```
…_BAREHANDS_CONTRACTS_JS__ → …_BAREHANDS_TARGET_JS__ → …_BAREHANDS_JS__ → …_SCENE_PAGE_JS__
```

Couverture : `tests/unit/test_barehands_target_js.py`.

**Deux étapes, et l'ordre n'est pas indifférent.**

1. **Quel objet** — le plus proche (`distancePx`), actionnable d'abord, et à
   égalité le premier cité.
2. **Quelle partie** — `pickRegion` sur les candidates de **cet** objet, qui
   sont toutes à la même distance : coin > bord > corps.

La priorité de région ne participe pas au premier choix, et c'est le cœur de la
Slice : « en recouvrement » veut dire *au même point*. Appliquée entre objets,
elle fait gagner le coin d'un cadre situé à 11 px sur le corps du bouton que le
doigt touche réellement — priorité 3 contre 1, la distance n'étant lue qu'en
troisième. Mesuré et épinglé
(`test_priority_settles_an_overlap_inside_one_object_never_between_two`).

Le bloc pur ne peut pas lire le contrat : il ne **réimplante** donc pas la
priorité, il la **reçoit** (`options.pickRegion`), et un résolveur construit
sans elle se refuse plutôt que d'en inventer une seconde.

**Géométrie des zones.** Dedans, les côtés dont on est à moins d'une bande, au
plus un par axe — le plus proche, sinon un point tiendrait « gauche » et
« droite » du même cadre, donc un coin qui n'existe pas. Dehors, les côtés
**franchis**, ce qui donne le bord qu'on approche et le coin quand on approche
en diagonale. Zéro côté = corps. Tout en **pixels de la fenêtre** :
`getBoundingClientRect` fait la conversion une fois, et les unités de scène
n'entrent jamais dans ce chemin.

**`elementFromPoint` participe sans décider.** Il dit seulement quelle candidate
est au-dessus au point visé, et celle-là est citée en tête pour que l'égalité de
distance ne se tranche pas sur l'ordre de création.

**Décision 3, tenue par la structure.** Une main dont aucun canal n'est
`pinching` ou `pressed` n'a **pas de cible** : il n'y a alors aucun élément
d'aperçu dans l'arbre — pas « caché », pas « transparent » : absent. C'est aussi
ce qui paie la performance : la lecture du DOM n'a lieu que sous intention.

**Décision 3 bis : savoir ce qu'on vise avant de le prendre.** La règle ci-dessus
refusait un curseur permanent, et elle a raison ; elle interdisait aussi, sans le
vouloir, la seule question qu'une main nue ne peut pas résoudre autrement :
*suis-je sur le bord, ou dans le corps ?* Les deux prises ne font pas la même
chose (décisions 8 à 11), elles sont séparées par quatorze pixels, et rien ne les
distinguait tant que les doigts n'avaient pas commencé à se refermer — trop tard
pour corriger sa visée. Le résolveur accepte donc un troisième état de main,
`hover`, qui se résout comme une visée (même géométrie, même hystérésis de zone)
mais ne se latche jamais (`locked` reste faux).

Trois bornes le gardent honnête, et c'est ce qui laisse la décision 3 vraie là où
elle visait :

- il n'est demandé que pour le canal **primaire** — le secondaire est une
  intention de clic droit, pas une visée ;
- seul ce qui a des **zones de manipulation** (capsule, fenêtre) le reçoit
  d'office ; **depuis la décision 49** (§ 17), tout le reste — étoiles `point`
  et `signal`, boutons, liens, champs — le reçoit aussi, mais **seulement sous
  une intention de pointer établie** (`token.pointing === true`, décision 46).
  Une main qui passe sans viser ne dessine rien ; un jeton sans `pointing`
  (console, doubles de test) garde la règle d'avant ;
- il ne va **qu'au dessin**. `targets()` — ce que la Slice 06 ouvre en capture, ce
  que la Slice 09 mesure, ce que la Slice 10 enregistre — reste vide hors
  intention. Les confondre aurait fait compter un cadre survolé pour une cible
  atteinte dans le taux de clics visés.

Le coût est borné par le même raisonnement : la collecte se sépare en un
**balayage** (`survey`, la lecture d'arbre) et un **filtrage par point** (`near`,
de l'arithmétique). Sous intention, les deux sont refaits à chaque image ; en
survol, le balayage est échantillonné (90 ms) et seul le filtrage suit la main —
hors intention, aucune manipulation n'est en cours, donc aucun cadre ne bouge
qu'un balayage de 90 ms raterait. L'aperçu de survol est dessiné à voix basse
(`data-hover="1"`), la visée sous intention à pleine intensité.

La règle vaut aussi pour le **contour hérité** (`DOM.hoverClass`,
`jarvis-hand-hover`), et c'est là qu'elle manquait : il s'ajoutait pour tout
jeton suivi au-dessus d'un élément interactif, sans pincement ni geste, si bien
qu'une main qui traverse la page entourait chaque bouton au passage. La preuve
« aucun élément d'aperçu dans l'arbre » ne parlait que du nouveau mécanisme.
Il suit désormais l'intention — et seulement là où l'aperçu n'entoure pas déjà
l'élément, parce qu'un contour d'accent autour d'un cadre bleu, jaune ou rouge
ajouterait une quatrième couleur à une règle où la couleur *est* le sens
(décision 23). Le chemin du clic — `hovered`, fentes de pointeur,
`pointerover` / `mouseover`, `createPinchDetector` — n'est pas touché : seule la
présentation a changé.

Ce qu'un consommateur reçoit est aussi **actionnable** : voir `pickRegion`
ci-dessus, la décision 3 y est une porte.

**Dynamique jusqu'à la descente, stable ensuite.** Sous contact (`pressed`), le
descripteur est **figé** — objet, région, zone et nom — quoi que fasse la main et
même si la collecte ne voit plus l'objet. C'est ce que la Slice 06 latche
(décision 13) : sans le gel, un glissement de 30 px changerait l'objet capturé au
milieu du geste. Une entrée par main **et par canal** : le gel de l'un ne gèle
pas l'autre.

**Décision 3 ter : le surlignage est un enfant de ce qu'il surligne.**
`boundsPx` n'est pas un descripteur — c'est *où l'objet est*, et l'objet, pendant
la prise, est justement en train de bouger. Figé avec le reste, le cadre jaune
restait planté à l'endroit de la saisie pendant que la fenêtre partait ailleurs.

La première correction a été de relire le rectangle de l'élément à chaque image.
Elle marchait, et elle était **fausse de structure** : deux objets dont l'un
mesure l'autre. L'aperçu est dessiné au début de l'image, la manipulation est
appliquée à la fin — le cadre porte donc toujours la position d'avant, une image
de retard, quelle que soit la finesse du suivi. Et il ne sait rien de ce que le
navigateur fait sans lui : `.sc-node` glisse en 420 ms (`transition:transform`)
et tourne sur son orbite (`animation`) ; un poursuivant verrait ces deux-là
comme une suite de sauts.

Le cadre est donc **un enfant du nœud qu'il surligne**, collé à ses quatre bords
(`inset:0`), et il n'écrit plus une seule coordonnée. Le parent porte la
position, la taille, sa transition et son orbite ; l'enfant les reçoit dans la
même peinture, exactement comme le titre d'une fenêtre suit la fenêtre. La barre
de zone suit la même règle : elle est posée par **insets** (« collée à droite,
du haut au bas, épaisse de la bande ») et non par un `left` calculé, si bien
qu'elle reste sur le bord tenu pendant qu'on l'étire. Visuellement l'aperçu est
au-dessus de l'objet ; hiérarchiquement il est dedans.

Trois conséquences, et chacune est un choix :

- **La feuille de style n'est plus portée par `#jarvisHands`.** Un cadre
  imbriqué vit sous la scène, hors de la surimpression : une règle qui
  commencerait par la racine ne l'atteindrait plus — elle ne serait pas moins
  précise, elle serait sans effet. Les classes `jh-` suffisent, elles sont à
  nous.
- **Le nœud visé passe devant ses frères** (`.sc-node:has(> .jh-target:not([data-hover="1"]))`),
  parce qu'un objet dont un voisin recouvre le bord ne répond pas à la question
  qu'on lui pose. Un objet seulement **survolé** ne bouge pas d'un cran : une
  main qui traverse la scène ferait sinon passer devant tout ce qu'elle croise.
  `!important`, parce que le placement de la scène écrit `z-index` en ligne à
  chaque rendu.
- **L'étiquette se pose dans le cadre** quand il est imbriqué : une fenêtre et
  une capsule coupent ce qui dépasse (`overflow:hidden`), et un nom invisible
  est, pour l'utilisateur, une cible sans nom. Sous 22 px de haut elle n'est pas
  dessinée du tout — elle recouvrirait la cible au lieu de la nommer.

**Ce qui ne peut pas porter son cadre** le garde dans la surimpression, positionné
comme avant : un élément remplacé ou vide (`input`, `select`, une image) n'a pas
d'enfants, et un élément `position:static` ferait résoudre `inset:0` contre un
tout autre ancêtre — le cadre ne serait pas en retard, il serait ailleurs. Ce
repli est sans conséquence parce qu'il couvre exactement les cibles qui **ne
bougent pas** sous la main : on ne déplace pas un bouton, on le clique. Ce qu'une
main nue déplace ou étire est un nœud de scène, et un nœud de scène est
`position:absolute`. Si cela cessait d'être vrai, le module le **dit** une fois à
la console plutôt que de laisser le retard revenir en silence.

La relecture du rectangle reste, mais elle a changé de rôle : elle n'est plus ce
qui fait suivre le cadre, seulement ce qui garde `boundsPx` honnête pour le repli
et pour ce que `targets()` publie. Un élément disparu du dessin rend un rectangle
vide : on garde alors le **dernier mesuré**, jamais celui de la prise — une
fenêtre qui disparaît au milieu d'un déplacement laisserait sinon son cadre
revenir d'un bond là où la main l'avait saisie.

Le ré-attachement, lui, se vérifie à chaque image : la scène réécrit le contenu
d'un nœud (`el.replaceChildren()` dans son `fill`) dès qu'un titre ou un état
d'exécution change, et emporte l'enfant avec. C'est un `parentNode !==` par
image, et c'est ce qui rend l'imbrication réparable au lieu de fragile — le cadre
revient tout seul à l'image suivante.

**Ce que la Slice 06 consomme** : `window.JarvisBarehands.targets()` rend, par
main et par canal, une `createTargetCandidate` (donc `objectId`, `region`,
`zone`, `axes`, `representation`, `boundsPx`, `distancePx`, `actionable`) plus
`handTrackId`, `channel`, `locked` et `feedback`. `createCapture({handTrackId,
channel, state, objectId, region, zone, t})` se construit directement dessus, et
`combineCaptures` prend la suite.

**Métadonnée de composant.** Un objet de scène déclare ce qu'il accepte par
`data-object-id` et `data-representation`, posés par
`control_center_scene_page.js`. La représentation n'est **pas** déduite des
classes : `sc-capsule` est la forme *dessinée*, qui retombe en capsule puis en
point quand la place manque — une fenêtre compacte perdrait alors ses zones sans
que sa géométrie ait changé. Représentation illisible ⇒ corps seul : refuser des
zones qu'on n'a pas su lire échoue du bon côté.

### Réglages du moteur (Slice 05)

Mêmes règles que ceux des Slices 03 et 04 : ils vivent dans
`JarvisBarehandsCore.DEFAULTS`, ils sont épinglés par
`test_the_controller_states_and_timings_still_match_the_contract`, et **changer
l'un d'eux, c'est le reporter ici**. Tous en **pixels de la fenêtre** : une zone
se vise à l'œil, pas à la paume.

| Réglage | Défaut | Rôle |
|---|---|---|
| `targetZonePx` | 14 | bande d'un bord : il faut y **entrer** pour prendre la zone |
| `targetZoneHoldPx` | 20 | bande qui la **garde** (hystérésis) |
| `targetZoneMaxRatio` | 0,3 | la bande **tenue** ne prend jamais plus que cette fraction du petit côté |
| `targetAssistPx` | 24 | portée d'assistance hors du cadre |
| `targetSwitchPx` | 8 | hystérésis de **sélection** : entre deux cibles, la tenue cède à une voisine plus proche d'autant, **ou** deux fois plus proche (`targetHoldRatio`), ou à 2 px, ou après un saut du jeton (décision 49) ; essai 0 – 12 |
| `targetAmbiguityMax` | 0,8 | borne d'**ambiguïté** : une prise hors cadre exige `d1 / d2 ≤` ceci, `d2` = voisine distincte la plus proche (décision 49) ; bornée à 0,5 – 1 |
| `targetHoldRatio` | 0,5 | seuil de **lâcher** de la tenue : elle cède quand la voisine est plus proche que ceci × `d(tenue)` (décision 49) ; au plus `targetAmbiguityMax` (refus à la construction) |

**Comment les trois se composent** (`JarvisBarehandsCore.targetBand`) :

```
tenue  = min(targetZoneHoldPx, min(w, h) × targetZoneMaxRatio)
entrée = tenue × (targetZonePx / targetZoneHoldPx)
```

Le plafond proportionnel ne borne que la bande **tenue** : c'est elle qui décide
du corps qui survit à une zone prise, donc c'est elle qui doit tenir dans la
fraction — la garantie « au moins 40 % de corps sur le petit côté » est celle
d'avant, au pixel près. La bande d'entrée s'en déduit en gardant le rapport des
deux réglages, si bien que **l'hystérésis ne peut plus s'annuler** sur un petit
objet.

Les deux bandes étaient auparavant plafonnées séparément par la même fraction,
et rendaient donc le même nombre dès que `0,3 × petit côté ≤ targetZonePx`,
c'est-à-dire sur tout objet de moins de 46,7 px : capsule (24 à 42 px dessinés,
`CAPSULE_MIN_HEIGHT_PX`) et fenêtre compacte (28 px, zonée) avaient une
hystérésis **nulle**, et l'aperçu clignotait entre le bord et le corps sur un
demi-pixel de tremblement. Elle ne survivait que sur les grands objets, là où le
clignotement gêne le moins.

| objet | dessiné | entrée | tenue | hystérésis |
|---|---|---|---|---|
| capsule minimale @1080p | 96×30 | 6,30 | 9,00 | 2,70 |
| capsule par défaut @1080p | 240×42 | 8,82 | 12,60 | 3,78 |
| capsule par défaut @720p | 160×28 | 5,88 | 8,40 | 2,52 |
| fenêtre compacte @1080p | 384×28 | 5,88 | 8,40 | 2,52 |
| fenêtre par défaut @1080p | 384×240 | 14,00 | 20,00 | 6,00 |

La dernière ligne est inchangée : c'était le seul cas où le plafond ne mordait
pas.

Deux relations, et les deux **se refusent à la construction** :

- `targetZonePx <= targetZoneHoldPx` — **quatrième** apparition de cette classe
  de défaut sur cette tâche, après `smoothing`, `wakeIntervalMs`/`wakeGraceMs` et
  `clickSlopPx`/`dragSlopPx`. Inversées, la zone se perd **plus tôt** qu'elle ne
  se prend et l'aperçu clignote précisément là où l'hystérésis existe pour qu'il
  ne clignote pas. Rien ne lève, rien ne tombe, et le symptôme se lit comme un
  tremblement de main. L'égalité reste permise : elle vaut « pas
  d'hystérésis ».
- `0 < targetZoneMaxRatio < 0,5` — à la moitié du côté, les deux bandes opposées
  d'un axe se rejoignent : il n'existe plus un seul point de **corps** dans une
  capsule de 24 px de haut, et la décision 8 devient inatteignable sur l'objet
  le plus courant de la scène.

`assistance` (§ 9, défaut **0,5**) multiplie `targetAssistPx` par `2 ×
assistance` : 0,5 rend exactement la portée par défaut, 0 coupe l'assistance et
1 la double. Le facteur 2 est ce qui fait du défaut des réglages le défaut du
moteur — sans lui, brancher le réglage à la Slice 07 aurait divisé la portée par
deux sans que personne n'ait rien changé.

Décision 24 : `window.JarvisBarehands.targetPreview(bool)` éteint le **dessin**,
pas la résolution — sans cette séparation, couper une aide visuelle couperait
aussi la manipulation. La Slice 07 y branchera `settings.targetPreview`, et
`targetAssistance(value)` à `settings.assistance`.

## 7. Interaction et capture (§7, décisions 10-19)

`INTERACTION` = `hover`, `click`, `context`, `drag_start`, `drag_move`,
`drag_end`, `scroll`, `select`, `move`, `resize`.
`CAPTURE_STATE` = `idle` | `captured` | `released` — une capture est latchée
jusqu'au relâchement (décision 13).

`createCapture({handTrackId, channel, state, objectId, region, zone, t})` valide
l'identité, la région et la zone. `channel` et `state` absents prennent leur
défaut (`primary`, `captured`) ; **inconnus**, ils se refusent — `state`
retombait sur `captured`, l'état latché, donc la capture ne se relâchait plus
jamais (décision 13) et rien ne disait pourquoi. Refus :
`barehands_capture_invalid`, `barehands_hand_track_id_missing`,
`barehands_region_unknown`, `barehands_zone_invalid`,
`barehands_capture_state_unknown`, `barehands_pinch_channel_unknown`.

### `combineCaptures(a, b)`

→ `{mode, axes, byHand, reason}`. Décide ce que produisent deux captures.

`axes` reste l'**union** : ce que le cadre peut bouger. `byHand` dit **quelle
main tient quoi**, indexé par `handTrackId`, chaque entrée portant
`{sides, axes}` : les côtés du cadre que cette main tire, et les axes qui en
découlent.

`byHand` existe parce que l'union seule ne sait pas exprimer la décision 16 :
bord droit + coin haut-droit et bord haut + coin bas-droit rendaient le même
`{resize, [x,y]}` alors qu'ils demandent des attributions **opposées**. Sans
lui, le moteur de la Slice 06 redériverait `ZONE_SIDES` / `SIDE_AXIS` chez lui
— exactement la duplication que ce module existe pour éviter.

Les **côtés** sont la donnée utile : deux mains peuvent tenir le même axe par
deux côtés opposés (le bas et le haut), ce qui est un redimensionnement
légitime et non un conflit.

| Situation | `mode` | `axes` | `reason` |
|---|---|---|---|
| une seule capture (état normal à une main) | `null` | — | `missing_capture` |
| la même main deux fois | `null` | — | `same_hand_twice` |
| un `objectId` absent des deux côtés (décision 12) | `independent` | — | `object_unidentified` |
| objets différents (décision 12) | `independent` | — | `different_objects` |
| **les deux** sont BODY (décision 8) | `null` | — | `both_captures_are_body` |
| une seule est BODY (décisions 10, 14) | `move` | `x,y` | `body_is_not_a_resize_handle` |
| même zone (décision 15) | `null` | — | `same_zone_rejected` |
| deux bords distincts | `resize` | union | — |
| bord + coin se recouvrant (décision 16) | `resize` | union — le bord garde le côté partagé, le coin ne garde que l'autre | — |
| deux coins sur un même côté (décision 17) | `resize` | union **moins** l'axe de ce côté, que ni l'un ni l'autre ne garde | — |
| deux coins opposés | `resize` | `x,y` | — |

Deux refus, et non des `reason`, parce qu'une entrée fausse y serait
indiscernable d'une vraie :

- une **zone hors table** d'un seul côté lève `barehands_zone_invalid`. Elle
  produisait un redimensionnement sûr de lui (`corner:top_left` +
  `edge:bogus` → `{resize, [x,y]}`) ; le motif `zone_unknown` que promettait
  ce tableau ne se déclenchait que si les **deux** zones étaient inconnues.
- une capture **sans identité de main** lève
  `barehands_hand_track_id_missing`, et une région hors table
  `barehands_region_unknown`. `byHand` est indexé par identité : sans elle,
  il n'y a pas d'attribution à rendre.

Deux BODY sur le même objet ne produisent **rien** : décision 8, BODY est de
l'interaction de contenu, pas une poignée de cadre. Avant, deux mains dans le
contenu d'une fenêtre emportaient la fenêtre entière. Quand une seule est
BODY, le déplacement appartient à la **seule main qui tient la zone**
(décision 10), et c'est elle seule qui apparaît dans `byHand`.

Décisions 18 et 19 (pas d'inversion, bornage à la taille minimale, rebasage
`RESIZE → MOVE`) appartiennent au moteur de la Slice 06 : la géométrie vit dans
`control_center_scene_interact.js`, en unités de scène (±160 × ±90), pas ici.

### Le moteur (Slice 06)

`JarvisBarehandsCore.createInteractionEngine(deps)` — logique pure, aucun DOM.
Il tient les captures, coordonne les mains et publie des `INTERACTION` ; la
moitié navigateur (les événements du DOM, et la scène qui tient le cadre) vit
dans le bloc navigateur de `control_center_barehands.js`. Couverture :
`tests/unit/test_barehands_interaction_js.py`.

**Rien n'est réimplanté, tout est injecté.** Le bloc pur est chargé seul par
node et ne peut lire ni les contrats ni la géométrie ; il les **reçoit**, comme
`createTargetResolver` reçoit `pickRegion`, et se refuse (`RangeError`) sans
eux :

| Dépendance | Ce qu'elle apporte |
|---|---|
| `contracts` | `combineCaptures`, `createCapture`, `createInteractionEvent`, `SIDE_AXIS`, `zoneSides`, `INTERACTION` |
| `geometry` | `JarvisSceneInteract` : `manipulateBox`, `rebaseManipulation`, `resizable`, `sameBox` |
| `world` | la scène qui tient le cadre (`window.JarvisScene.frames`) |
| `dom` | la sortie de compatibilité (`scrollable`, `emit`) |
| `slotOf` / `onRelease` | la fente de pointeur de la main ; le relâchement de la cible figée |

**Cycle d'une capture.** Elle s'ouvre sur un `down` de la Slice 04, sur la cible
**figée** de la Slice 05 (décision 13 : sans le gel, un glissement de 30 px
changerait l'objet au milieu du geste) ; elle se ferme sur `up` (l'action
part : clic, contexte, sélection) ou sur `cancel` (rien ne part — la perte n'est
jamais un relâchement court). Une capture par main **et par canal**.

**Rien ne bouge avant que la main ait glissé.** Une manipulation s'arme quand
l'intention du contact devient `drag` — `dragSlopPx` de la Slice 04, mesuré sur
la **paume**, pas un seuil de plus. C'est ce qui garantit qu'un clic sur un bord
ne déplace pas le cadre, et ne l'**épingle** donc pas (toute géométrie de
l'utilisateur épingle, décision 9).

**Mais le seuil dit *si* la main glisse, jamais *de combien*.** Le plan s'ancrait
sur les paumes de l'image où il s'ouvre, c'est-à-dire après que le seuil eut été
franchi : les vingt-six pixels (et davantage si la main est partie vite) étaient
perdus pour de bon, le curseur devançait le cadre de cette distance-là pendant
tout le geste, et le cadre se posait en arrière de la main qui le lâchait. Le
premier ancrage lit donc la paume **à la descente** (`downPalm`, relevée à
l'ouverture de la capture) et le cadre rattrape sa course à l'image où il s'arme
— ce que fait une souris depuis toujours.

La condition sur l'image compte autant que la paume : un plan qui s'ouvre
**longtemps** après l'armement — la prise avait d'abord été refusée, la fenêtre
n'était pas mesurable, l'objet n'était pas dessiné — commence là où la main est.
La main a voyagé pendant ce refus, et lui rendre cette course téléporterait le
cadre. Seul le plan qui s'ouvre *sur l'image même de l'armement*
(`armedFrame === frameIndex`) reçoit sa descente ; tous les autres ancrages sont
ceux de la décision 19.

**Trois repères, trois rôles**, et les confondre est le piège de cette couche :
la **paume** (`palmX`/`palmY`) est où la main *est*, donc ce qui déplace un
cadre ; le bout de l'index est ce qu'elle *vise*, donc le pointeur ; l'ancre est
ce qu'elle visait avant de se refermer, reportée sur la paume (§3). La phase dit
lequel un événement porte.

**Ce que produit une capture**, selon ce qu'elle tient :

| Ce qui est tenu | Effet |
|---|---|
| une zone, une main | déplacement du cadre entier (décision 10) |
| deux zones compatibles, même objet | redimensionnement contraint (11, 16, 17) |
| le corps d'une capsule ou d'une fenêtre | **contenu** (décision 8) : jamais le cadre |
| le corps d'une étoile `point`/`signal` | déplacement : c'est sa seule prise (D3) |
| deux corps sur une étoile `point`/`signal` | la **première** main continue ; la seconde est un refus |
| canal secondaire | `context` au relâchement, jamais une manipulation (21, 23) |

Seules les captures du canal **primaire** sur un objet identifié entrent dans un
couple. Le corps y entre aussi, et c'est voulu : c'est `combineCaptures` qui doit
dire que corps + zone déplace et que corps + corps ne produit rien. Le filtrer
avant rendrait les décisions 8, 10 et 14 inatteignables et les réécrirait dans le
moteur.

**Chaque motif du contrat est traité**, y compris ceux que le chemin réel
n'atteint pas : `same_hand_twice` écarte la capture du couple (une main ne se
couple pas à elle-même) et la première tient seule ; `object_unidentified` et
`different_objects` laissent les mains indépendantes ; `both_captures_are_body`
sur une **capsule ou une fenêtre** l'**attrape à deux mains** (25/09/2026, retour
utilisateur — deux bandes de 14 px étaient inatteignables pour deux mains qui
tremblent) : le moteur prête à chaque main le coin de son côté, lu sur la
position relative des deux paumes quand le couple se forme puis figé, et
`combineCaptures` en tire le redimensionnement de deux coins opposés — le
contrat, lui, rend toujours `both_captures_are_body` ; sur une étoile `point`/`signal`, dont le corps
n'est pas du contenu mais sa seule prise, la **première** main (la plus ancienne
à la descente) continue de la déplacer et la seconde est refusée
(`star_moves_with_one_hand`) : geler le geste en cours punirait la main qui
avait raison, et le figer sans un mot était indiscernable d'une panne ;
`same_zone_rejected` et `axes_all_neutralized` sont des **refus**, et un motif
inconnu en est un aussi — jamais un silence. Un refus s'écrit à l'écran, sur la
ligne qui porte déjà les gestes étouffés (RÈGLE ZÉRO).

Quatre refus sont **du moteur** et non du contrat : `object_not_drawn` (rien à
tenir dans la scène), `frame_not_resizable` (décision D3),
`viewport_unavailable` (la fenêtre de la scène ne se mesure pas — sans elle,
`pxToUnits` retomberait à 1:1, soit six fois trop de course, en silence) et
`side_held_twice` (l'invariant des décisions 16/17, qui **se dit et se saute**
au lieu de terminer la session). S'y ajoute `target_not_actionable`, une
défense en profondeur : le résolveur de la Slice 05 est la porte de la décision
3 et ne publie plus rien de non actionnable, mais ce moteur est injectable et ne
suppose pas son appelant.

**Rebasage, et ses deux déclencheurs.** À chaque changement de plan — une main
qui entre, une main qui se retire, l'armement lui-même, une main re-détectée
sous une **autre** identité de piste — la référence devient le cadre **tel qu'il
est** et les mains **là où elles sont** (`rebaseManipulation`). La décision 19
(`RESIZE → MOVE`) en est le cas nommé ; le cadre ne saute à aucun.

Le second déclencheur est ce que la signature (`mode | axes | qui tient quels
côtés`) ne peut pas voir : **un plan qui n'a pas tourné à l'image précédente**.
Un plan survit à ses suspensions — une prise refusée (`same_zone_rejected`,
`axes_all_neutralized`, `frame_not_resizable`, `viewport_unavailable`,
`side_held_twice`), et surtout une main que le suivi perd le temps d'un
clignement puis retrouve **sous le même identifiant**, ailleurs. La main, elle,
continue de voyager ; sans rebasage à la reprise, tout ce voyage s'appliquait en
une image (mesuré : 68 unités pour un clignement de trois images). Le plan porte
donc le **numéro de l'image** où il a conduit pour la dernière fois, et un trou
vaut un changement de signature.

**Toutes les mains du couple, ou aucune.** Une main sans paume à cette image
(un trou du suivi, pas un relâchement : la capture vit jusqu'à `lostGraceMs`) ne
laisse pas l'autre tirer seule. Son côté ferait sinon office d'ancre — le cadre
se redimensionnait de travers pendant le clignement — et publier pour une main
sans paume posait `barehands_interaction_invalid`, mot pour mot, à l'écran. La
manipulation **se suspend** pour cette image, en silence (un trou d'une image ne
mérite pas une ligne qui clignote), et reprend rebasée.

**Géométrie et unités.** `manipulateBox` est le **seul** endroit où des pixels de
la fenêtre deviennent des unités de scène (`pxToUnits`, `vp.scale` ≈ 6 px/unité
en 1080p). Il reçoit `combineCaptures().axes` tel quel — un axe neutralisé par
la décision 17 n'y est pas, donc il ne bouge pas — et, pour un
redimensionnement, le déplacement de chaque **côté** déjà attribué.
`resizeBySides` borne à `MIN_SIZE`/`MAX_SIZE` : la taille finale est donc
toujours positive, et deux mains qui se croisent s'arrêtent à la taille minimale
au lieu de retourner le cadre (décision 18). Il ne connaît plus de bord (22/09/2026) :
l'écran visible et les commandes de la page sont les bords de la **tenue** de la
scène (`JarvisSceneInteract.createHold`), communs à la souris, à la main et au
clavier — la zone sûre, calibrée pour 1280 × 720, n'en est plus un. `MAX_SIZE` sous `MIN_SIZE`
**se refuse au chargement** du module : `clamp(v, lo, hi)` rend `hi` quand
`lo > hi`, donc le maximum gagnerait et la décision 18 s'inverserait sans un mot.

**Aucun réglage nouveau.** La Slice 06 n'ajoute aucune constante à `DEFAULTS` :
l'armement réutilise `dragSlopPx`, la grâce d'identité `lostGraceMs`, et les
tailles viennent de `MIN_SIZE`/`MAX_SIZE` de la scène.

### La compatibilité DOM (Slice 06)

Architecture § 7 : *ne pas encoder tout le comportement en `PointerEvent`
synthétiques*. Le modèle de manipulation est le sien ; les événements du DOM
restent une sortie de **compatibilité** pour le contenu, là où la page écoute
déjà une souris.

| Interaction | Sortie DOM |
|---|---|
| `click` | `pointerdown`/`mousedown`/`pointerup`/`mouseup`/`click` sur l'élément sous le **point visé à la descente**, livré après l'image |
| `context` | `contextmenu`, bouton 2 |
| `drag_start`/`drag_move`/`drag_end` | `pointerdown`/`move`/`up`, ou `pointercancel` sur annulation |
| `scroll` | défilement **réel** du premier ancêtre défilable, plus un `wheel` |
| `select` | focus et sélection d'un champ ; ailleurs, l'événement sémantique seul |
| `move` / `resize` | **aucune** : la scène les applique par sa couture |
| `empty_press` | `CustomEvent` `jarvis:barehands-empty-press` sur `document` (`{x, y, channel}`), seulement si le résolveur n'a **rien** à portée (décision 70) ; jamais de `mousedown` synthétique |

**Le clic n'a qu'une source : le moteur d'intention.** Le détecteur hérité
(`createPinchDetector`) cliquait à l'**entrée** du contact, sur le rapport brut —
sans qualité de suivi, sans rejet du poing, sans marge entre canaux — si bien que
deux images d'un pouce frôlant l'index devant le visage suffisaient, et que
chaque prise commençait par un clic sur ce qu'elle saisissait. Il reste mesuré
(`token.click`), jamais livré. `CLICK` part au **relâchement** d'une capture qui
n'a ni conduit un cadre ni glissé (`armed` : le glissement que le canal décide en
cours de route sur la course de la paume), au point visé à la descente — au
relâchement, le point filtré suit l'index qui se rouvre. L'adaptateur le range
(`takeClicks`) et le contrôleur le livre après l'image, pour qu'un clic qui
éteint Bare Hands n'interrompe pas une image à moitié traitée. Une zone refusée
qui a glissé ne clique donc plus. Et le corps d'une **étoile** n'émet aucune séquence de
pointeur : la page de scène lirait un glissement sur `.sc-node` comme un
déplacement de cadre, c'est-à-dire exactement ce que la décision 8 interdit, par
un autre chemin.

### La couture de la scène (Slice 06)

`window.JarvisScene.frames` (`control_center_scene_page.js`) :
`begin(objectId)` → `{box, representation}` ou `null`,
`preview(objectId, box, mode)`, `commit(objectId, box, mode)`,
`cancel(objectId)`, `viewport()`. Elle tient le cadre par **la même tenue que la
souris et le clavier** (le bureau des tenues
`JarvisSceneInteract.createHoldDesk` : `take`, `to`, `drop`, `cancel`) au lieu
d'une seconde géométrie, donc l'épinglage, les
bords, l'objet figé pendant la tenue et l'affichage optimiste sont les mêmes partout.

**Les boîtes de la couture sont dans le repère du dessin** (22/09/2026). `begin`
rend la boîte telle qu'elle est **dessinée** à la prise — tour et ampleur de
l'orbite compris —, celle que la main voit et saisit ; le moteur calcule dedans
(`manipulateBox`), et `preview`/`commit` reçoivent des boîtes de ce même repère.
C'est la page qui en déduit, au lâcher, la place à enregistrer
(`JarvisSceneLayout.holdPlace` : le tour défait). Avant, `begin` rendait la place
enregistrée et `commit` l'enregistrait telle quelle : l'objet sautait de 300 à
400 px au lâcher, en miroir du geste. `mode` accompagne `preview` parce qu'un
déplacement (la tenue glisse d'un bloc le long d'un bord) et un
redimensionnement (chaque côté s'arrête à son bord) se bornent différemment.
Comme pour la souris, l'objet tenu est figé à l'écart de sa prise (`sc-held`)
pendant que le reste du champ tourne, et sa place est calculée pour le tour du
lâcher. Si la fenêtre ou le champ changent pendant la tenue, elle se refonde
(`rebase`) : la boîte suivante du moteur devient la référence, et seuls ses
écarts à elle comptent (`createRelay`, ancré sur le départ de la tenue refondue :
si la refonte a borné le cadre au bord, la main le rattrape en revenant, comme
contre un mur) — le cadre ne saute pas. Une prise pendant le dégel d'un clic
l'arrête et part de ce qui est affiché (QA 5 : 12 → 144 px avant). Le pointeur étant
inséré **avant** la page de scène, il la lit à l'appel et non au chargement.
Une souris qui se pose sur un cadre tenu à mains nues **gagne** : la tenue
s'annule, parce que c'est le geste le plus explicite des deux. Une annulation
(main perdue, veille, extinction) rend le cadre à sa place et n'envoie rien, la
même réponse que `pointercancel`.

### `createInteractionEvent({type, handTrackId, slot, objectId, x, y, dx, dy, channel, tool, axes, t})`

L'événement que le moteur de la Slice 06 publiera sous les noms
d'`INTERACTION` → objet gelé `{schemaVersion, kind:'interaction', type,
handTrackId, slot, pointerId, objectId, x, y, dx, dy, channel, tool, axes, t}`.

- `x` / `y` — **pixels de la fenêtre**, requis : une interaction se produit
  quelque part.
- `dx` / `dy` — déplacement de défilement, en pixels de la fenêtre. Requis
  pour `scroll`, `0` ailleurs.
- `axes` — les axes contraints d'un `move` ou d'un `resize` : ce que rend
  `combineCaptures().axes`, repris tel quel.
- `channel` / `tool` — défauts `primary` / `pointer` quand ils sont absents,
  **refusés** quand ils sont inconnus. Un événement n'est pas un réglage :
  `normalizeTool` tolère l'inconnu parce qu'il normalise un schéma stocké.

Refus : `barehands_interaction_invalid`, `barehands_interaction_unknown`,
`barehands_hand_track_id_missing`, `barehands_interaction_position_missing`,
`barehands_interaction_delta_missing`, `barehands_axis_unknown`,
`barehands_tool_unknown`, `barehands_pinch_channel_unknown`,
`barehands_slot_out_of_range`.

## 8. Outils (§8, décision 25)

`TOOL` = `pointer` | `pan` | `select`,
`TOOL_DEFAULT = 'pointer'`, `normalizeTool(value)` retombe sur le défaut. Les
outils disent « ce que la main veut dire » et restent distincts des réglages :
un outil se choisit en pleine session et ne se calibre pas ; un réglage se
persiste et dit comment Bare Hands se comporte. **L'écran tient désormais les
deux à deux endroits distincts** (décisions 11 et 14, Slices 02 et 03) : les
réglages dans l'onglet Expérimental, les outils dans la palette de gauche,
atteignable en pleine session — ce qu'un modal de réglages n'est pas. La
distinction se voit donc encore plus qu'elle ne s'écrivait. Le champ `tool`,
lui, ne bouge pas : même porte (`saveSettings`), même normalisation, même
refus nommé pour un outil inconnu.

### La palette d'outils du bord gauche (décisions 11 à 13, Slice 03)

**Le sélecteur canonique d'outil se déplace** (handoff
`jarvis-board-orbital-ui-workspace-rail`, Slice 03, D5). Roue d'outils
allumée, la surface canonique de sélection d'outil est le **second niveau de
Sélection › Bare Hands** dans la roue (activation secondaire de l'entrée
« Bare Hands » : clic droit, pincement pouce + majeur, `ContextMenu`,
`Maj+F10`), et non plus la bande fixe, retirée de la vue par défaut. Les
invariants ci-dessous valent pour ce sous-arc à l'identique, et
`tests/unit/test_selection_method_browser.py::test_tools_reachable_in_bare_hands_subarc_single_write_path`
les éprouve dans Chrome :

| Invariant de la bande | Dans le sous-arc |
|---|---|
| exactement les outils installés | `JarvisBarehands.tools()` (= `describeTools()`) à chaque ouverture, aucune liste en dur |
| outil sans moteur pas un contrôle | `aria-disabled="true"`, « non installé », motif dans le nom accessible ; choix inerte et journalisé |
| outil actif lisible | `menuitemradio` + `aria-checked` + point de coche (hors nom accessible) |
| un seul chemin d'écriture | `JarvisBarehands.tool(id)` → `saveSettings({tool})` ; un refus remonte en notification avec sa cause |
| synchronisation bidirectionnelle | relu à chaque ouverture ; la bande (toujours installée) suit par sa couture |
| aide, diagnostic, calibration atteignables | mêmes entrées, même sous-arc : Veille (`choose('sleep')`), Aide, Diagnostic, Calibration (`runQuick`, refus motivé du contrôle du haut) |

Réglages et Tester restent dans l'onglet de réglages Bare Hands. Roue éteinte
(drapeau, retiré en Slice 04 de ce handoff), la bande décrite ci-dessous
reste la surface, inchangée — c'est le retour arrière.

**La palette de gauche est la surface canonique de sélection d'outil en V1**
(roue d'outils éteinte).
`control_center_barehands_hud.js` — le même module que le contrôle de cycle de
vie, parce que c'est la même famille et le même coin d'écran — dessine sous la
main une bande verticale **fixe** de trois icônes en trait, dans l'emplacement
`#barehandsPalette` que `control_center.html` déclare (rang d'empilement 30,
sous le contrôle à 32 et sous son sélecteur à 36, que la palette ne doit jamais
recouvrir).

| Ce qu'elle garantit | Comment |
|---|---|
| exactement les outils **installés** | peuplée par `describeTools()` à chaque peinture ; aucune liste en dur |
| un outil sans moteur n'est **pas** un contrôle | état `absent` : gris, barré, `aria-disabled="true"`, motif `UNAVAILABLE` dans l'infobulle, clic sans effet et journalisé |
| l'outil actif est **immédiatement** lisible | trois canaux : l'échelle de tons, un **rail** de forme, et le **nom** écrit sous la bande |
| un seul chemin d'écriture | le clic appelle `JarvisBarehands.tool(id)`, donc `saveSettings({tool})` — aucun magasin d'outils parallèle |
| synchronisation **bidirectionnelle** | abonnée à `openToolSeam` (l'outil) **et** `openLifecycleSeam` (la disponibilité) ; un `tool()` de console, une réponse de serveur ou un rechargement repeignent la bande, l'onglet de réglages fermé |
| indépendance des réglages | la palette ne lit ni n'ouvre `SET` ; ouvrir les réglages n'est requis pour rien |

**Les trois états** sont écrits une seule fois dans la feuille et portés par
`data-bh-tool-state`, exactement comme la Slice 01 porte ses cinq tons sur
`data-bh-tone` : `active` (fond, halo, rail), `idle` (trait bleu sobre),
`absent` (gris, barré, sans halo). Le bouton, son halo, son rail et son libellé
lisent la même définition par héritage de propriétés personnalisées ; « actif »
ne peut donc pas vouloir dire deux choses à deux endroits.

**Clavier.** `role="toolbar"`, `aria-orientation="vertical"`, un seul arrêt de
tabulation (curseur mouvant), flèches dans les deux axes, `Home`/`End` aux
bouts, `aria-pressed` sur chaque bouton. Les flèches **déplacent le focus sans
choisir** — c'est le changement assumé par rapport au `moveTool()` supprimé des
réglages, qui enregistrait à chaque touche : dans un formulaire c'était la
sémantique d'un groupe de radios, sur l'écran principal c'eût été une écriture
réseau par frappe et le sens de la main qui change sous les doigts. Le
sélecteur de mode de la Slice 02 a tranché la même question pour la même
raison. Les outils sans moteur restent **sur** le chemin du clavier
(`aria-disabled`, pas `disabled`) : `moveTool()` les sautait, et leur motif
n'était alors lisible que par une souris qui survole.

**Bare Hands indisponible.** La palette **ne disparaît pas** et **ne fait pas
semblant d'agir**. Éteinte, en panne ou en démarrage, elle s'atténue
(`data-bh-live="false"`), perd le halo — le halo veut dire « quelque chose
tourne » depuis la Slice 01 — et garde son rail et son nom, parce que l'outil
choisi reste vrai : c'est un réglage persisté, et il s'appliquera au réveil.
Elle reste donc **utilisable** : préparer son outil avant d'allumer est un
choix légitime, et le désarmer aurait forcé un détour par les réglages, ce que
la décision 11 supprime. La veille s'arrête à `sleep` : là, la caméra est tenue
et la posture en C rend la main tout de suite. La palette ne **redit jamais**
le cycle de vie à l'écran — le contrôle qui le porte est dans la même colonne,
100 px au-dessus, et son étiquette dit déjà ÉTEINT / DÉMARRAGE / INTERROMPU ;
ce qu'elle ajoute est ce que le contrôle ne dit pas, à savoir ce que devient
**l'outil** pendant ce temps-là.

**Déplacer, ancrer, pivoter sont reportés** (décision 13), donc rien n'en
esquisse l'affordance : pas de poignée, pas de `draggable`, pas de bascule
d'orientation. Sous 700 px la bande suit le contrôle sur le bord gauche et
resserre ses icônes ; elle reste verticale.

**Les refus sont confinés.** La palette s'installe dans son **propre** bloc
`try` : son emplacement absent ou la couture d'outil manquante donnent
`barehands_palette_host_missing` / `barehands_palette_seam_missing` à la
console, et le contrôle de cycle de vie — le plus important des deux
(décision 1) — reste entier. Un outil installé dont ce module n'a pas le dessin
reste **choisissable** (c'est son dessin qui manque, pas son moteur), porte un
substitut en pointillés et se dit sous `barehands_palette_icon_missing` au
chargement.

**Les commandes de capture ne sont pas des outils** (session-context-recording,
Slice 10, décisions D14/D15). Capture d'écran, enregistrement audio et
enregistrement d'écran ont vécu dans un rail **frère** de la palette
(`#captureRail`) ; depuis la Slice 04 de l'orbital UI ce sont des commandes
de la roue d'outils (depuis la refonte roue/dossier, les lignes Capture
d'écran, Enregistrer l'écran et Enregistrer l'audio de sa catégorie Capture),
plus les indicateurs `#recIndicators`, au haut-gauche tant qu'un
enregistrement est ouvert (`control_center_capture_wheel.js`, sur le
contrôleur `control_center_capture_rail.js`). Rien n'en entre dans `TOOL`,
`describeTools()`, `#barehandsPaletteStrip` ni `data-bh-tool` : un outil est
un choix **exclusif** tenu par les réglages, une capture un canal
**concurrent** tenu par Core, et les captures restent utilisables Bare Hands
éteint ou absent. Contrat : `docs/capture.md` › *Interface*.

**Un outil est une exigence sur la cible, et rien d'autre.** `TOOL_CAPABILITY`
donne la capacité de chacun, et cette capacité **est** un mode de contenu du
moteur (`CONTENT_MODE` dans `control_center_barehands.js`) — sauf
`TOOL_CAPABILITY_CONTEXTUAL`, qui est l'absence d'exigence :

| Outil | Capacité | Installé | Ce qu'il exige de la cible |
|---|---|---|---|
| `pointer` | `contextual` | oui | rien : le moteur décide de ce qu'il y a sous la main |
| `pan` | `scroll` | oui | que la cible défile |
| `select` | `select` | oui | un champ de saisie ou une étoile de la scène |

**La couche d'annotation est délibérément hors du périmètre V1.** `highlighter`
et `draw` ont été **retirés** de `TOOL`, `TOOL_CAPABILITY`, `TOOL_LABEL`, de la
palette et du miroir serveur (`barehands_test_mode.TOOLS`). Ils y étaient
déclarés, refusés partout et possédés par **aucune Slice** : la Slice 07 en
était le seul propriétaire et elle a livré. Deux outils sur cinq étaient donc
une promesse que rien n'allait tenir, et un outil grisé pour toujours se lit
comme une panne permanente. La palette offre maintenant exactement ce qui
marche : `pointer`, `pan`, `select`. Un nom retiré n'est pas « déclaré sans
moteur », il est **inconnu** : `toolCapability('draw')` et
`POST /api/barehands {"tool":"draw"}` rendent tous deux
`barehands_tool_unknown`.

**La recette d'extension, elle, est conservée** — c'est le mécanisme qui refuse,
pas les deux noms, qui avait de la valeur. Restent en place et testés :
`SERVED_CAPABILITIES` (distinct de `TOOL_CAPABILITY`), `toolInstalled`,
`INSTALLED_TOOLS`, le `reason` de `describeTool`, le refus serveur
`barehands_tool_not_installed`, le grisé motivé de la palette et la porte
`tool_not_installed` de `openCapture`. Ajouter demain une couche d'annotation,
c'est : une entrée dans les trois tables, puis servir `annotate` dans le moteur
et l'ajouter à `SERVED_CAPABILITIES`. Tant que la dernière marche manque,
l'outil est **déclaré, grisé avec son motif, et refusé partout** plutôt
qu'enregistré sans effet. Trois tests l'exercent en déclarant l'outil qu'une
Slice future déclarerait — `ink`, capacité `annotate`, non servie — plutôt
qu'en l'affirmant :
`test_barehands_tools_settings_js::test_a_tool_declared_without_an_engine_refuses_every_capture`
(par la couture `contracts` du moteur) et
`test_barehands_test_mode::test_a_tool_declared_without_an_engine_is_still_refused_by_its_own_name`
couvrent le **mécanisme de refus**, chacun par un maillon : le premier remplace
`toolCapability` seul, le second élargit `TOOLS` seul. Aucun des deux n'exécute
les trois étapes déclarées ci-dessus, si bien que ni `INSTALLED_TOOLS`, ni
`describeTool`, ni `describeTools` — ce que la palette dessine — n'avaient
jamais vu l'outil futur : la recette *comme recette* n'était exercée par rien.
`test_the_extension_recipe_is_walked_end_to_end_and_not_only_its_refusal` écrit
donc la Slice future dans le contrat lui-même et la lit **dans les deux sens** :
déclaré sans être servi, l'outil est grisé avec son motif et refusé partout ;
sa capacité ajoutée à `SERVED_CAPABILITIES`, la porte s'ouvre. C'est cette
bascule qui est la promesse, et elle ne tenait que par lecture du code.

`SERVED_CAPABILITIES` liste les capacités que le moteur sert ;
`toolInstalled(tool)` n'est donc pas un drapeau écrit à la main mais une
lecture de cette table, et `INSTALLED_TOOLS` s'en déduit. `describeTools()`
rend ce que la palette dessine — nom, capacité, disponibilité et **le motif**
d'une indisponibilité (`barehands_tool_not_installed`), parce qu'un outil grisé
sans motif est indiscernable d'une panne. `toolCapability(value)` **refuse** un
nom inconnu (`barehands_tool_unknown`) : ce n'est pas un schéma stocké, c'est
une question sur une table ; `normalizeTool` garde sa tolérance documentée.

**Ajouter un outil**, c'est : une entrée dans `TOOL`, une dans
`TOOL_CAPABILITY`, une dans `TOOL_LABEL` ; puis, pour qu'il soit *installé*,
servir sa capacité dans le moteur et l'ajouter à `SERVED_CAPABILITIES`. Un test
de parité refuse un outil sans capacité et une capacité servie sans outil, et
un second compare la table du contrat à son miroir serveur
(`barehands_test_mode.TOOLS` / `INSTALLED_TOOLS`) **en exécutant** le contrat.

**Ce qu'un outil ne touche pas.** Les zones de manipulation (décisions 9 à 11)
et le corps d'une étoile `point`/`signal` (décision D3) sont des **poignées de
cadre**, pas du contenu : un bord reste un bord quel que soit l'outil, et le
corps d'une étoile reste sa seule prise. Les rendre à l'outil actif ferait
disparaître le redimensionnement dès qu'on choisit la Main, et immobiliserait
les étoiles sous tout autre outil que le pointeur — en silence.

**Une combinaison outil/cible impossible se refuse et se dit.** `openCapture`
rend `tool_target_unsupported` (la cible ne peut pas honorer la capacité) ou
`tool_not_installed` (le moteur ne sert pas cette capacité, défense en
profondeur : ce moteur est injectable et ne suppose pas que son appelant a
filtré). Les deux remontent sur la ligne `jh-note` qui porte déjà les gestes
étouffés de la Slice 04 et les prises refusées de la Slice 06, avec **leur
propre phrase** — une main qui se pose et ne fait rien serait indiscernable
d'une panne. L'outil actif voyage aussi sur chaque `INTERACTION` publiée
(§ 7) : un consommateur qui reçoit un `scroll` peut savoir s'il vient du
contenu ou de l'outil Main.

## 9. Réglages (§9), version 2

> **Vous implantez un point d'entrée de parcours (Slice 08, Slice 09) ?** Lisez
> d'abord le contrat `flow_unconfirmed` du § 12. En un mot : un appel qui ne
> lève pas n'est **pas** une preuve, donc un parcours doit **confirmer** en
> résolvant `true` ou `{ok:true}`. Tout le reste — `undefined`, `null`, `false`,
> un objet muet comme `{}` ou `{ok:false}` — est un refus
> `barehands_flow_unconfirmed`, et JARVIS dira à l'utilisateur que ça n'a pas
> démarré. C'est le prix d'entrée pour être annoncé.

`SETTINGS_SCHEMA_VERSION = 2`. `normalizeSettings(raw)` accepte l'absence et le
partiel, et rend toujours une valeur complète et bornée :

| Clé | Défaut | Bornes | Ce qu'elle fait vraiment |
|---|---|---|---|
| `enabled` | `false` | — | allume/éteint ; éteint, la caméra est rendue |
| `targetPreview` | `true` | — | décision 24 : éteint, l'aperçu est retiré **tout de suite** ; la cible continue d'être résolue |
| `sleepTimeoutMs` | `30000` | 5 000 – 600 000 | décision 7 : le délai réel du retour en veille (`controller.configure`) |
| `tool` | `pointer` | `TOOLS` installés | § 8 |
| `assistance` | `0.5` | 0 – 1 | portée d'assistance = `targetAssistPx × 2 × assistance` |
| `sensitivity` | `1` | 0,25 – 4 | **divise** `clickSlopPx` et `dragSlopPx` |
| `tutorialSeen` | `false` | — | persisté ; **compatibilité** — plus écrit ni dessiné depuis la Slice 07B (§ 13) |
| `calibrationEnabled` | `true` | — | décision 27 ; **lu par la Slice 08** : décoché, le bouton « Calibrer… » est grisé et `JarvisBarehands.calibrate()` refuse |
| `diagnostics` | `false` | — | §12 : lecture à l'écran (`jh-diag`), présente ou **absente** de l'arbre |

`SETTINGS_BOUNDS` tient les bornes une seule fois : l'écran dessine ses
curseurs dessus, `normalizeSettings` borne dessus, le serveur refuse dessus.
**Une borne inversée se refuse au chargement du module** — `clamp(v, lo, hi)`
rend `lo` quand `lo > hi`, donc tous les réglages seraient épinglés sur une
valeur unique, sans exception ni test rouge. Même classe que `MIN_SIZE`/
`MAX_SIZE` à la Slice 06 : il n'y a pas de constructeur là où vit la table.

**Il n'en reste qu'un décoratif, et l'écran le dit toujours.**
`calibrationEnabled` est **vivant depuis la Slice 08** : décoché, le bouton
« Calibrer… » est grisé avec son motif et `JarvisBarehands.calibrate()` refuse
`barehands_calibration_disabled` — c'est la décision 27 rendue exécutable, et
c'est bien ce réglage-là que le code nomme depuis l'affinage d'UI, l'extinction
de Bare Hands ayant pris le sien (`barehands_calibration_lifecycle_off`, § 10).
`tutorialSeen` traverse toujours la route, le fichier et la normalisation, et
**plus personne ne l'écrit** depuis la Slice 07B : le parcours qu'il décrivait a
été retiré. Sa case a quitté l'onglet avec lui — une case qui interroge
l'utilisateur sur l'achèvement d'un parcours inexistant n'est pas un réglage.
Il reste au schéma pour ne pas imposer une montée de version à trois fichiers
pour un seul booléen inerte (§ 13,
`docs/legacy/barehands-tutorial-retirement.md`). Tous les autres sont
**vivants** :
`applyToEngine(settings)` est le seul endroit qui les porte au moteur, et un
réglage qui n'y trouverait pas sa ligne n'aurait pas sa place dans la table.

**Et « le seul endroit » n'est pas une preuve : chaque réglage a un test qui
part de l'écran et finit sur un comportement.** La reprise de la Slice 07 a
mesuré que cinq lignes de `applyToEngine` pouvaient disparaître sans qu'un seul
test tombe, parce que les tests appelaient la **porte du moteur**
(`overlay.showDiagnostics(true)`, `targetAssistance(0)`, `configure({…})`), ce
qui prouve la méthode et jamais le câblage. La règle est donc : un réglage se
vérifie en l'écrivant **là où l'utilisateur l'écrit** — une case, un curseur,
un bouton de palette — puis en regardant ce que la main fait. Et le moteur se
relit : `controller.options()`, publié par `JarvisBarehands.engine()`, rend ce
qu'il applique vraiment (`sleepTimeoutMs`, `clickSlopPx`, `dragSlopPx`,
`wakeHoldMs`, `wakeIntervalMs`), en lecture seule — sans elle, la seule façon
de relire le moteur était de le reconfigurer, donc « réglage enregistré » et
« réglage appliqué » n'étaient pas distinguables.

**Écrire un réglage : trois refus nommés, aucun silence.**

| Ce qui arrive | Ce que fait `saveSettings` |
|---|---|
| une écriture est déjà en vol (`view.busy`) | rend `null`, **avec** bandeau, toast et ligne de console — les contrôles de l'écran sont désarmés, donc seul un appelant sans écran (voix, console) y arrive, et c'est lui qui n'a rien à lire |
| `patch.tool` est un nom **inconnu** | `toolCapability` lève `barehands_tool_unknown` **avant** la normalisation : la valeur ne part pas sur le fil et ne retombe jamais sur `pointer` |
| le serveur refuse ou le réseau tombe | l'ancienne valeur revient au moteur (`applyToEngine(previous)`) **et** à l'écran |

`normalizeTool` garde sa tolérance : elle sert à relire un schéma stocké. Une
**écriture** est une question posée à la table des outils (§8), et la réponse
est non. Un outil déclaré mais **sans moteur** passerait cette porte et se
ferait refuser par le serveur, seul à savoir ce qu'il sert : les deux refus
gardent leur phrase et leur auteur. La table n'en déclare aucun depuis que la
couche d'annotation est hors V1 (§8), mais la porte reste la recette
d'extension.

**`enabled` est le seul dont l'état moteur ne passe pas par `applyToEngine`**, et
son échec d'écriture a donc sa propre règle. Décocher libère la caméra *avant*
l'écriture, exprès (l'objectif n'attend pas le réseau). Si l'écriture échoue,
on **ne rallume pas** : rouvrir la caméra — et son invite de permission — parce
qu'un *enregistrement* a échoué ferait faire à la machine ce que personne n'a
demandé. L'écran suit donc le moteur (la case se décoche), et la divergence qui
reste — le serveur, lui, dit toujours « allumé » — est **nommée** dans le
bandeau et dans un toast : Bare Hands sera de nouveau allumé au prochain
chargement. Le toast est nécessaire parce que ce chemin s'atteint panneau
fermé, par `JarvisBarehands.disable()`.

**`sensitivity` divise les deux tolérances, pas une.** Le même facteur des deux
côtés, donc l'invariant `clickSlopPx <= dragSlopPx` (Slice 04) traverse intact
quelle que soit la sensibilité ; n'en diviser qu'une le ferait **refuser** aux
sensibilités hautes. Et `1` rend exactement les défauts du moteur — règle posée
par l'assistance à la Slice 05 : quand un réglage stocké multiplie une
constante du moteur, c'est le défaut du réglage qui doit rendre le défaut du
moteur, sans quoi brancher le champ serait à soi seul une régression invisible.

**Septième paire dangereuse : `sleepTimeoutMs <= wakeHoldMs`.** C'est la
première que les réglages rendent atteignable. Sous `wakeHoldMs`, la seconde de
posture en C coûte plus cher que tout le temps qu'elle achète : on réveille, et
la veille a déjà repris la main à l'image suivante. La session **cycle** en
détruisant à chaque tour les identités de piste et les fentes de pointeur —
exactement la panne que la reprise de la Slice 03 a mesurée par un autre
chemin. `options()` la refuse, donc `createController` **et**
`controller.configure` la refusent, chacun là où le réglage arrive ; la borne
basse du contrat (5 000 ms) est cinq fois au-dessus, ce qui protège l'écran
mais pas un appelant, et c'est pour ça que le refus est au moteur.

**Le numéro de schéma est lu, pas seulement estampillé, et c'est la couture de
migration.** `schemaVersion` absent vaut « écrit par nous ». `1` est
**converti** (`SETTINGS_MIGRATED_VERSIONS`) : côté page la v1 portait déjà les
neuf clés, la conversion est donc une re-estampille ; côté serveur un bloc v1
ne portait que `enabled`, et les huit autres clés prennent leur défaut. Tout
autre nombre lève `barehands_schema_version_unsupported`, dans
`normalizeSettings`, dans `fromServerState` et dans `normalizeProfile`. C'est
ce refus qui est devenu le point d'entrée de la prochaine migration : y
accepter la version précédente et la convertir, plutôt que de la laisser passer
muette. Côté serveur, `load` est **tolérant** (un fichier abîmé ne rend pas
Bare Hands injoignable) : une version étrangère n'est pas devinée, on n'en
garde rien et Bare Hands reste éteint ; c'est `apply` qui refuse, avec son code.

**Une version stockée étrangère est ARCHIVÉE, puis remplacée par les défauts.**
Tolérant ne veut pas dire muet. `load` rendait les défauts en silence et la
première écriture ordinaire remplaçait le bloc — `apply` part de `load()`,
c'est-à-dire des défauts, et réécrit la clé entière. Un utilisateur qui monte
de version, redescend et recoche Bare Hands perdait ses réglages sans qu'un mot
passe à l'écran ni dans le journal. Trois choses ferment ça :

| Ce qui manquait | Ce qui le porte |
|---|---|
| distinguer « défauts parce qu'illisible » de « défauts parce que neuf » | `barehands_test_mode.inspect(settings)` → `{present, stored_schema_version, unreadable, archive_key}`, publié par `describe()` sous `stored_schema_version` (`null` si rien n'est enregistré), `unreadable` et `archived` |
| ne pas détruire | `archive_unreadable(settings)`, appelé par `apply` **avant** l'écriture : le bloc part **tel quel** sous `barehands_test_mode_archived_v<N>`, à la racine du fichier de réglages |
| le dire | bandeau de l'onglet Expérimental (`storedHtml`), et deux lignes de journal : `settings.barehands.foreign_version` à la lecture (une par processus, la lecture étant fréquente) et `settings.barehands.archived` à l'écriture |

`schema_version` reste **ce que ce serveur écrit** : il valait 2 quoi qu'il ait
lu, et c'est précisément ce qui rendait les deux situations indiscernables.
Points fixés : la clé d'archive porte la **version archivée**, donc deux
retours en arrière depuis deux versions différentes laissent deux archives ; un
numéro non numérique va sous `…_vunknown` plutôt que sous `…_v-1` ; une archive
de la même version est remplacée par la plus récente, et la ligne de journal le
dit (`replaced_previous_archive`) ; un refus d'écriture n'archive **rien**, une
archive étant une conséquence de l'écriture et non de la tentative. Le bloc est
archivé **sans normalisation** — le normaliser reviendrait à perdre ce qu'on
prétend garder, à commencer par les clés que cette version ne connaît pas.

**Asymétrie connue, et laissée telle quelle.** Le contrat JS compare la version
après conversion numérique : `"2"` et `schemaVersion: 1` passent. Le serveur,
lui, compare la valeur reçue et refuse les deux. Sans conséquence aujourd'hui
— `toServerPayload` estampille toujours un nombre, donc une chaîne ne traverse
jamais le fil — mais une v3 qui supposerait la symétrie trébucherait ici.
Durcir le côté page refuserait au passage un bloc stocké en `"2"` qui
fonctionne : le rapprochement appartient à la migration qui en aura besoin, pas
à un durcissement isolé.

**La route accepte les neuf réglages depuis la Slice 07.** `toServerPayload`
reste le **seul chemin légal** vers `POST /api/barehands` : il normalise,
borne, renomme en `snake_case` (`SETTINGS_WIRE_KEYS`, la seule table de
passage, testée aller-retour) et estampille `schema_version`. `fromServerState`
fait le chemin inverse. Élargir encore la route, c'est monter
`barehands_test_mode.SCHEMA_VERSION` **et** `SETTINGS_SCHEMA_VERSION` dans le
même changement. Le serveur refuse, avec un `code` stable repris dans
`X-Jarvis-Error-Code` : `barehands_bad_payload`, `barehands_unknown_field`,
`barehands_enabled_missing`, `barehands_enabled_not_boolean`,
`barehands_setting_not_boolean`, `barehands_setting_not_a_number`,
`barehands_setting_out_of_range`, `barehands_tool_unknown`,
`barehands_tool_not_installed`, `barehands_schema_version_unsupported`. Une
clé **absente** garde ce qui est enregistré : `{"enabled": false}` seul reste
une écriture valide, ce qui est la raison d'être de cette route.

Rappel de la Slice 00 (constat F5) : `barehands_test_mode` n'est
délibérément **pas** dans `/api/settings`. Sa paire de routes dédiée applique le
réglage à chaud sans dépendre de la validité du reste des réglages. Et l'onglet
« Expérimental » reste une surface **partagée** (jusqu'à la Slice 06 de `jarvis-settings-ui-reorganization` :
Bare Hands y est devenu trois entrées du registre des Réglages, `docs/settings/interface-interactions.md`) : Bare Hands le crée
(`TABS.push`) et enveloppe `renderTab` ; `control_center_scene_settings.js`,
inséré après, enveloppe à son tour et **préfixe** sa section. La Slice 07
n'ajoute aucun module de page et ne touche pas à cette chaîne : elle écrit deux
sections de plus dans le même `modalContent.innerHTML`, donc l'ordre
d'injection documenté à `control_center.py:224-226` est intact.

## 10. Profil de calibration (§10, décisions 28-32)

> **Le parcours de calibration sera appelé par la voix autant que par le bouton**
> (§ 12). Son point d'entrée `JarvisBarehands.calibrate()` doit donc **confirmer**
> son démarrage en résolvant `true` ou `{ok:true}` ; `undefined`, `null`,
> `false` et l'objet muet sont des refus `barehands_flow_unconfirmed`. Tant que
> le point d'entrée n'existe pas, le canal refuse proprement avec
> `barehands_flow_absent` — rien à faire pour que ça marche, tout à faire pour
> que ce soit annoncé honnêtement.

`PROFILE_SCHEMA_VERSION = 3` (v3 depuis la Slice 04 adaptative : bloc `tuning`
des valeurs d'essai acceptées, décision 48 ; la v2 et la v1 se convertissent).
Un seul profil visible, valeurs internes par main
(décision 28). Un seau **par latéralité de `HANDEDNESS`** : `hands.left`,
`hands.right` et `hands.unknown`. Le troisième existe parce que
`createHandObservation` retombe sur `unknown` dès que le traqueur n'étiquette
pas la main (§2 : la latéralité est un indice, pas une identité) — sans lui,
toute main non étiquetée perdait sa calibration en silence.

| Clé par main | Unité | Bornes |
|---|---|---|
| `pressRatio`, `secondaryPressRatio` | sans unité (fraction de la paume) | 0,05 – 0,9 |
| `releaseRatio`, `secondaryReleaseRatio` | sans unité (fraction de la paume) | 0,05 – 1,5 |
| `jitterPx` | **pixels de la fenêtre** | 0 – 200 |
| `travelSlopNorm` | **fraction de la largeur de l'image** (0..1) | 0,002 – 0,014 |
| `reachNorm` | `{x,y,w,h}` en **coordonnées normalisées 0..1 de l'image**, comme les points d'un `HandFrame` — jamais des pixels | 0 – 1 |
| `quality` | 0..1, confiance de la mesure | 0 – 1 |

**Mesuré n'est pas calibrant.** `PROFILE_METRIC_KEYS` = `jitterPx`, `reachNorm`,
`quality` : mesurées, rangées, affichées, mais lues par **aucune** fonction du
moteur, donc elles ne lèvent pas `calibrated` (Slice 04 adaptative, READINESS
D4 — un profil qui ne portait que `jitterPx` se disait calibré). Lèvent le
drapeau : les quatre seuils et `travelSlopNorm` (`PROFILE_CALIBRATING_KEYS`).
Une valeur de `tuning` lève `tuned`, pas `calibrated` (Slice 06 adaptative,
round 4 — corrigé ici à la Slice 10, la phrase disait l'inverse). Miroir
`barehands_profile.METRIC_KEYS`, tenu par parité. **Balayé à la Slice 10**
(`test_barehands_migration_sweep.py`) : chaque clé calibrante change le moteur
effectif (`composeEffective`) et lève le drapeau, aucune métrique ne fait ni
l'un ni l'autre ; l'onglet ne liste sous « Calibré » que les clés calibrantes,
les métriques à part (« mesuré aussi, sans effet sur le moteur »).

**`tuning`** (v3, décision 48) : les valeurs d'essai **acceptées**, pour le
moteur entier — les quatre seuils de pincement **pour les mains sans paire
mesurée** (`pressRatio`, `releaseRatio`, `secondaryPressRatio`,
`secondaryReleaseRatio`, paires strictes, relâchement rangé sous `wakeGapMin`
rangé, sinon 0,46),
`pressFrames`, `releaseFrames`, `releaseMs`,
`releaseDeltaRatio`, `releaseDoubtMaxMs`, `clickSlopPx`, `dragSlopPx`,
`clickMaxMs`, `clickStillnessMin`, `minCutoffHz`, `betaCutoff`, `stillSpeedPx`,
`moveSpeedPx`, `targetZonePx`, `targetZoneHoldPx`, `wakeHoldMs`, `wakeScore`,
`wakeGapMin` (28/09/2026) et les sept clés `pointing*`. `null` = non accepté. Bornes = bornes d'essai
(`PROFILE_TUNING_BOUNDS`, miroir `barehands_profile.TUNING_BOUNDS`), sauf
`clickSlopPx` / `dragSlopPx`, rangés **à sensibilité 1** (valeur effective ×
`sensitivity`, bornes 0,75 – 192 / 1,5 – 416). Lecture tolérante (bornée, une
paire inversée tombe en entier), écriture stricte
(`barehands_profile_tuning_invalid`, `_out_of_range`, `_unknown_field`).

**Version 2 (Slice 08)**, et la v1 se **convertit** (`PROFILE_MIGRATED_VERSIONS`)
au lieu de se refuser : ses six mesures restent valides, `travelSlopNorm` et
`stages` prennent leur défaut — ce qui est exactement ce que dit un profil
dérivé avant que le parcours n'existe. Deux ajouts :

- **`travelSlopNorm` règle le résidu pixels-contre-paumes de la Slice 04.**
  `clickSlopPx`/`dragSlopPx` sont en pixels de la fenêtre quand tout le reste du
  moteur mesure en paumes : le même geste vaut ~3 fois plus de pixels en 1920
  qu'en 640. **La paume n'est pas la réponse** pour autant. Aucune des deux
  unités n'est invariante aux deux variables — la paume l'est à la distance à
  la caméra mais pas à la résolution, la fraction d'image l'inverse — et c'est
  pour ça que la question était restée ouverte. Ce qu'on borne ici est un
  déplacement **à l'écran**, donc une grandeur d'écran ; et la distance à
  laquelle l'utilisateur se tient est déjà dans la mesure, puisque c'est lui qui
  l'a faite, à sa place habituelle. Application :
  `clickSlopPx = travelSlopNorm × largeur de la fenêtre`, `dragSlopPx` gardant
  le rapport d'usine **par défaut**, tant qu'il n'est pas réglé lui-même (la
  composition complète — `tuning`, `sensitivity`, bornes d'essai, essai en
  cours — est la décision 48). Résidu nommé : un utilisateur qui se
  rapproche franchement de la caméra après s'être calibré doit recalibrer —
  strictement moins que la constante unique d'avant, qui valait pour toutes les
  résolutions et tous les utilisateurs à la fois.
- **Décision 31 amendée (tâche adaptative, Slice 09, décision 69) :
  l'enregistrement est fusionné.** Une calibration ne réécrit plus le profil
  entier : seules les valeurs mesurées pendant la séance, et l'état des étapes
  réussies, changent ; une étape passée ou ratée garde les valeurs et l'état
  enregistrés. « Une étape ratée laisse ses clés nulles » ne vaut plus que
  pour un profil qui ne les avait pas déjà. Voir la décision 69.
- **`stages` dit quelles étapes ont abouti** (décision 31). `STAGE` =
  `neutral` | `c_pose` | `pinch_primary` | `pinch_secondary` | `aim` | `drag` |
  `resize` | `natural_motion` | `aim_no_click` (les deux dernières, exemples
  négatifs, ajoutées **en fin** par la Slice 03 adaptative, décision 47 : un
  profil v2 qui ne les porte pas se relit, elles valent alors `skipped`) ;
  chacune porte `{status, reason, samples}` avec
  `STAGE_STATUS` = `ok` | `failed` | `skipped` (les trois mots de `FLOW_STATUS`,
  et l'inclusion est tenue par un test — voir § 11) et un `reason` de la liste fermée
  `STAGE_REASON` (`barehands_stage_no_hand`, `…_timeout`,
  `…_too_few_samples`, `…_not_separable`, `…_out_of_band`, `…_needs_two_hands`,
  `…_cancelled`, `…_scene_unavailable`). `skipped` n'est pas `failed` : une étape qu'on n'a pas jouée
  et une étape jouée qui n'a pas abouti ne demandent pas la même chose à
  l'utilisateur. Un `ok` portant un motif, ou un `failed` **muet**, se refusent
  (`barehands_stage_report_inconsistent`) — un échec sans raison ne se distingue
  pas d'une panne.

**`null` est une absence, pas un zéro.** `Number(null)` vaut `0`, qui est fini :
une valeur non mesurée était bornée sur son **minimum** au lieu de rester nulle.
Sans conséquence tant que rien ne relisait un profil — l'entrée venait toujours
d'un objet partiel où la clé *manquait*. Mais un profil persisté est du JSON, et
du JSON porte des `null` explicites : relire un profil vierge rendait les huit
mesures « calibrées » à leur plancher, `calibrated` vrai sans qu'une mesure ait
eu lieu, `updatedAt` au 1<sup>er</sup> janvier 1970, et `profileValue` rendant
ce plancher **au lieu du défaut du moteur** — la décision 31 défaite par une
conversion de type. La Slice 08 est la première à relire un profil ; c'est elle
qui a trouvé la mine. L'assertion qui la tient est un **aller-retour** :
`normalizeProfile(JSON.parse(JSON.stringify(toProfilePayload(p))))` doit rendre
`p`.

**Aucune image ni vidéo** : seulement des paramètres dérivés et des métriques
(décision 32) — et c'est tenu **en structure**, pas en intention. Deux gardes,
qui ne se doublent pas :

1. `normalizeProfile` est une **liste blanche** : il reconstruit le profil clé
   par clé, donc une clé que le schéma ne nomme pas n'atteint jamais le fil —
   pas parce qu'on la refuse, parce qu'on ne la recopie pas. `reachNorm` est
   rebâtie de ses quatre nombres. `toProfilePayload` est le seul chemin légal
   vers la route du profil, comme `toServerPayload` l'est pour les réglages.
2. Ce que la liste blanche ne protège pas, c'est le **schéma lui-même** : rien
   n'empêchait une Slice ultérieure d'ajouter à `HAND_PROFILE_DEFAULTS` une clé
   acceptant un objet libre, et la décision 32 serait tombée sans qu'une ligne
   change ailleurs. `assertDerivedOnly` est donc posée sur la **forme**, au
   chargement du module — même idiome que l'inversion de `SETTINGS_BOUNDS` — et
   sa sonde est **pilotée par le schéma** : elle présente à chaque clé mesurable
   et à chaque champ d'étape une suite de points, une image en base64 et un
   objet libre, puis vérifie ce que la normalisation en laisse passer. Un profil
   rempli à la main ne dirait rien d'une clé que personne n'aurait pensé à
   remplir. Mesuré : ajouter une clé `sampleFrames` qui recopie son entrée fait
   **refuser le chargement du module**.

   **Une sonde refusée avant le gate n'est pas une couverture.** Un refus de la
   normalisation est une réponse *sûre* — la valeur n'est pas passée — mais le
   `catch(_refused){continue}` avalait justement les deux champs que la
   décision 32 nomme comme le risque : une `reachNorm` portant une sonde brute
   dégénère (`w`/`h` à zéro) et se fait refuser avant d'atteindre le gate, et
   `reason` était systématiquement accompagné de `status:'ok'`, ce qui rend le
   rapport incohérent et le fait refuser lui aussi. La sonde présente donc en
   plus deux formes **bien formées** — une portée valide qui porte une clé de
   trop, et un motif libre sous un statut non `ok` — qui traversent la
   normalisation entière et arrivent au gate à tous les coups. Mesuré des deux
   côtés : une `reachNorm` qui recopie son entrée, ou un `reason` qui cesse
   d'être borné à sa liste fermée, font refuser le chargement du module.

La poser en plus sur chaque charge utile serait la « seconde vérité » que ce
dépôt refuse (Slice 12) : par-dessus la liste blanche, elle ne pourrait pas
échouer.

- `normalizeProfile(raw)` : une valeur non mesurée vaut `null` ; `calibrated`
  est vrai dès qu'**une** mesure **calibrante** existe, quelle qu'elle soit —
  une calibration partielle est valide (décision 31) — et faux si rien n'a été
  mesuré, quoi qu'annonce l'entrée. La liste des clés est lue du profil
  lui-même, donc une mesure ajoutée par une Slice ultérieure (Slice 08,
  `secondaryPressRatio`, décisions 21-22) compte sans qu'on y repense. Elle
  n'en citait que trois sur sept : le drapeau et la donnée se contredisaient,
  et une porte qui teste `calibrated` relançait la calibration pour toujours
  tout en utilisant déjà la mesure.

  **`quality` ne lève pas le drapeau** (`PROFILE_METRIC_KEYS`, miroir
  `METRIC_KEYS` côté route). C'est une *métrique* de la séance et non un seuil —
  aucun `profileValue` du moteur ne la lit — mais `deriveProfile` l'écrit pour
  **tout seau de main ayant vu une image**. Une séance dont les sept étapes
  avaient échoué persistait donc `calibrated: true` : l'onglet affichait
  « Calibré le … », le toast annonçait « Bare Hands utilise vos mesures »
  (faux), la branche « sans aucune mesure » du journal ne tirait jamais, et
  « Effacer le profil » s'activait pour un profil sans une seule mesure. Le
  drapeau répond à « le moteur a-t-il été adapté à cette main ? » ; une
  métrique qui ne l'adapte pas n'a pas le droit d'y répondre oui. Elle reste
  bornée, persistée et affichée. **L'exclusion s'écrit, jamais l'inclusion** :
  une clé ajoutée demain calibre par défaut. Le compte du récapitulatif
  (`measuredCount`) et celui du journal (`measured`) suivent la même règle,
  faute de quoi la coque et le profil se contredisaient.
- **Une mesure impossible se refuse**, elle ne s'applique pas :
  - `pressRatio >= releaseRatio` (le pincement ne pourrait jamais se
    relâcher, la main resterait collée à l'objet capturé) →
    `barehands_profile_thresholds_invalid`, pour le canal primaire comme pour
    le secondaire ;
  - `reachNorm` de largeur ou de hauteur nulle (tout l'écran ramené sur un
    point, ce qui défait le repli qu'elle devait remplacer) →
    `barehands_profile_reach_invalid`.
- `profileValue(profile, handedness, key, fallback)` : le seuil calibré s'il
  existe, sinon le défaut du moteur (décision 31). Une latéralité hors
  `HANDEDNESS` lève `barehands_handedness_unknown` et une clé hors profil
  `barehands_profile_key_unknown` — sans quoi une faute de frappe rendait le
  défaut du moteur et se lisait comme « pas calibré ».
- V1 est statistique/seuils, sans apprentissage personnalisé ni apprentissage
  continu (décisions 29, 30).

### Le parcours (Slice 08)

`jarvis/runtime/control_center_barehands_calibration.js`
(`window.JarvisBarehandsCalibration`). Deux choses y vivent, et c'est la
**décision 26** qui les met ensemble : la **coque** de surimpression, et le
**parcours**. La coque ne sait rien de la calibration — elle affiche des
étapes — et c'est ce qui permettra au tutoriel (Slice 09) de la reprendre sans
la modifier. `createFlowOverlay({document, now, setInterval, clearInterval})`
rend `open/step/progress/note/target/buttons/report/expired/elapsedMs/close/isOpen`,
plus `regions/mount/clear/flash/flashing` depuis la refonte ci-dessous, et
`deadline` depuis la machine à phases (Slice 06). Rien n'a jamais été retiré ni
renommé : le tutoriel (§13) reçoit la même coque sans une ligne de changement.

#### La coque plein cadre et ses cinq régions (refonte, Slice 05)

**Décisions 18 à 21, architecture §6.** La composition d'origine — une carte
centrée de 560 px, avec son fond, son ombre et son rayon de 20 px, posée au
milieu d'un noir plat — a été **refusée par l'utilisateur**. Pas réglée :
remplacée. Ce qui la remplace n'est pas une carte plus grande, c'est
l'absence de carte.

**Le voile** (`jf-veil`). Une couche à part, sous la mise en page, qui porte le
flou et l'assombrissement. Le point qui fait la différence : l'assombrissement
passe par `backdrop-filter: brightness(.76)` et non par une nappe opaque, donc
la scène JARVIS garde sa **couleur** derrière au lieu d'être recouverte de gris
— « plus atmosphérique, moins noir mort » est une propriété du filtre, pas du
dosage d'un noir. `saturate(118%)` l'empêche de virer au gris, une teinte bleue
en haut dit que c'est un mode JARVIS et non un voile générique, et la nappe
posée par-dessus reste légère (`.52`). Un `@supports not (backdrop-filter…)`
l'opacifie là où le flou n'existe pas : sans lui, la scène traverserait le
titre qu'elle doit laisser lire.

**Amendé à la Slice 10 adaptative (QA réelle).** Sous Chrome, la racine de la
coque s'anime en opacité (`jfEnter`, remplissage `both`) : elle devient la
racine du fond filtré, le flou ne voit plus la page, et le panneau Agents, les
pastilles et les barres se lisaient à travers le rapport (capture 1440 × 900).
Le voile est désormais **opaque**, comme celui du test (Slice 09) : un
dégradé bleu nuit plein (`#07111b → #040a12`), la teinte JARVIS du haut et une
vignette — pas de noir plat, mais plus rien de la page ne transparaît. Tenu
par `test_the_veil_is_opaque_so_the_page_never_bleeds_through_the_shell`.

**La mise en page** (`jf-step`, le nom n'a pas bougé parce qu'il n'a jamais
désigné une boîte). Une grille plein cadre en trois rangées —
`auto / minmax(0,1fr) / auto` : bandeau haut, **scène au milieu**, pied en bas.
Elle déclare `max-width:none; background:none; border:0; border-radius:0;
box-shadow:none`, et ces cinq déclarations sont lues par un test : c'est la
seule façon de distinguer « la carte a été retirée » de « la règle a été
oubliée ailleurs ».

**Les cinq régions nommées** — le contrat que les parcours suivants lisent au
lieu d'inventer chacun leur géométrie dans le centre laissé libre :

| région | classe | qui la remplit |
|---|---|---|
| `demo` | `jf-demo` | le parcours, par `mount()` — la démonstration |
| `exercise` | `jf-exercise` | le parcours, par `mount()` — la cible de l'exercice |
| `feedback` | `jf-feedback` | la coque y tient `jf-note` ; le parcours peut y ajouter |
| `progress` | `jf-progress` | **la coque seule** (`progress()`) |
| `controls` | `jf-controls` | **la coque seule** (`buttons()`) |

- `regions()` rend les nœuds eux-mêmes (`demo, exercise, feedback, progress,
  controls, stage, header`), ou `null` si la coque est fermée — et **ne la
  construit pas** : une image qui arrive après Échap ne doit pas faire
  réapparaître une surimpression que l'utilisateur vient de quitter.
- `mount(région, nœud)` place, `clear(région)` retire **exactement ce que
  `mount` a posé** : vider `feedback` en bloc emporterait la ligne de
  commentaire de la coque, et la RÈGLE ZÉRO perdrait sa phrase sans que
  personne l'ait demandé.
- `mount('progress'|'controls', …)` **lève**, et le message nomme le
  propriétaire. Les y laisser monter serait le défaut plausible par excellence :
  les deux sont réécrites à chaque étape, donc le contenu disparaîtrait sans un
  mot.
- `step()` vide `demo`, `exercise` et l'ajout de `feedback`, exactement comme il
  redessine les boutons. Une démonstration qui survivrait à son étape montrerait
  la main d'une **autre** consigne, et l'utilisateur ferait le geste affiché.
- La scène porte `color: var(--jf-accent)`. C'est le crochet du dessin de main
  de la Slice 04 : ses tracés sont en `currentColor`, donc une main montée dans
  `jf-demo` est bleue sans rien savoir de la coque. La coque ne dessine **aucune
  main** elle-même — `control_center_barehands_hand_art.js` est le seul
  alphabet de formes, et en poser un second était la faute à éviter.

**Décision 21 : le bleu guide, le vert félicite brièvement.** `flash(ms)` pose
`data-flash="ok"` sur la racine pour une durée **bornée** (`FLASH_MAX_MS`,
2000 ms) ; l'horloge qui peint déjà le compteur l'éteint. Une durée absente,
nulle, négative ou non finie se **refuse** ; une durée excessive est ramenée au
plafond plutôt que levée, parce que lever au milieu d'une image *réussie*
tuerait le parcours pour un geste que l'utilisateur a bien fait. `flashing()`
lit l'échéance et non l'attribut. Le changement d'étape et la fermeture
l'éteignent. Il n'existe aucun chemin qui laisse le vert allumé, et c'est
exprès : l'ACTIVE vert a été retiré par l'utilisateur lui-même (décision 5)
parce qu'une couleur de succès permanente cesse de signaler un succès.

**La RÈGLE ZÉRO traverse la refonte inchangée** : le rail de progression et les
segments d'étape disent que ça tourne, le titre et la consigne disent quoi —
grands et **hauts** (décision 19) —, `12 s` / `8 s restantes` disent depuis
combien de temps, mot pour mot comme avant, et la croix permanente (au coin de
l'**écran** désormais, plus d'une carte), Échap et le bouton de l'étape disent
comment sortir.

**Adaptation et mouvement.** Deux paliers, parce que ce n'est pas seulement la
largeur : `max-width:720px` (gouttière de 16 px, commandes pleine largeur) et
`max-height:560px` — une fenêtre basse manque de hauteur, et un titre qui
mangerait la scène rendrait l'exercice injouable. Sous
`prefers-reduced-motion`, tout s'arrête, mais ce qui *portait l'information* est
**remplacé** plutôt que supprimé : la cible perd sa pulsation et gagne un halo
fixe plus marqué, parce qu'« accessible » ne peut pas vouloir dire
« inutilisable ».

**L'empilement ne bouge pas** : coque 2147482000, surimpression des mains
2147483000. Les jetons dessinent **au-dessus** de la coque, exprès — une
calibration pendant laquelle on ne voit pas sa propre main ne sert à rien.

**`note(text, kind, holdMs)` — la seule ligne qui puisse être tenue**
(Slice 10). Les deux parcours la réécrivent à **chaque image**, puisque leur
`paint()` est appelé par la cadence de la caméra : une phrase posée par
quelqu'un d'autre vit 16 à 33 ms. C'est ce qui est arrivé au reçu d'une
commande vocale pendant un tutoriel — et la coque couvre le panneau
(`z-index` 2147482000 contre 70), sans toast posé dans ce cas, donc le refus
n'était lisible nulle part, dans le seul cas qu'on regarde. `holdMs` tient la
phrase un temps **borné** : les notes sans `holdMs` — toutes celles des deux
parcours — ne l'effacent pas avant son échéance, et rien d'autre ne change
pour elles ; une note **avec** `holdMs` remplace toujours la précédente, le
plus récent de ce que l'utilisateur a demandé étant ce qu'il attend de lire.
Jamais infinie : un état qui dure toujours est interdit par la même règle que
celui qu'on ne voit pas, et l'étape doit pouvoir reprendre la parole. La tenue
est remise à zéro à l'ouverture et à la fermeture de la coque.

**Décision 27 : optionnelle et explicite.** Rien ne mesure avant qu'on l'ait
demandé. Deux portes, une seule implantation : le bouton « Calibrer… » de
l'onglet Expérimental et `JarvisBarehands.calibrate()`, que le canal de
commandes appelle (§ 12). `calibrate()` **confirme** en résolvant
`{ok:true, flow:'calibration', step, steps}` dès que la coque est à l'écran et
que la première étape tourne — le **démarrage**, pas la fin : l'échéance du
canal est de trois secondes et un parcours en prend trente. Deux refus, rendus
`{ok:false, code}` (donc `barehands_flow_unconfirmed` côté canal) **et** dits à
l'écran, parce que c'est le seul endroit où leur cause exacte survit :
`barehands_calibration_disabled` (`calibrationEnabled` décoché) et
`barehands_calibration_no_camera`.

> **Un code par cause, depuis l'affinage d'UI.** Ces deux-là étaient trois :
> `barehands_calibration_disabled` servait **à la fois** le réglage décoché et
> l'interrupteur éteint, et seule la phrase les distinguait. Un code existe
> pour qu'une machine puisse brancher dessus ; un code qui ne discrimine rien
> que la phrase ne dise déjà mieux ne fait pas son métier — et c'est la voix
> qui le payait, puisque le canal ne remonte au cerveau qu'un code et un
> `reason`. Les deux remèdes sont incompatibles : cocher « Proposer la
> calibration », ou choisir Veille/Actif sur le contrôle en haut à gauche.
> L'interrupteur éteint prend donc `barehands_calibration_lifecycle_off`,
> nommé d'après le cycle de vie pour qu'aucun lecteur ne le confonde avec le
> réglage. Le module HUD avait déjà tranché dans ce sens en inventant
> `barehands_hud_surface_missing` pour sa troisième cause plutôt que de la
> déguiser en « décoché » : on suit ce précédent au lieu de le contredire.
> L'alias déprécié `tutorial` hérite du nouveau code tel quel (§ 13).

Un second appel pendant que la
coque est ouverte **confirme** (`already:true`) : répondre « non » ferait dire à
JARVIS que ça n'a pas démarré devant une coque ouverte à l'écran.

**Le parcours réveille, il n'allume pas.** `calibrate()` réveille (`activate`
est déjà dans la table du canal) mais **ne touche pas** l'interrupteur maître :
le § 12 garde `enable`/`disable` hors du canal parce que ce canal transporte le
cycle de vie (veille, réveil, parcours), pas les réglages — et un parcours qui
allumerait au passage ferait entrer l'interrupteur par un autre nom, sans reçu
ni refus propres. Ce n'est pas une prérogative de l'utilisateur : l'interrupteur
est un réglage que le cerveau lit et écrit, par sa propre route (§ 12).

**Les onze étapes, ce qu'elles mesurent, et comment elles échouent**
(décision 31 : chacune réussit ou échoue **seule**, et ce qui n'est pas mesuré
garde le défaut du moteur) :

| Étape | Mesure | Clé(s) du profil | Échecs propres |
|---|---|---|---|
| `neutral` | tremblement au repos, 95e centile de l'écart **brut ↔ filtré** | `jitterPx` | trop peu d'échantillons |
| `c_pose` | **vérifie**, ne calibre pas : écart, portée et score contre la bande effective | *(aucune)* | majeur trop près du pouce, écart trop bas/haut, index replié |
| `pinch_primary` | bande parcourue entre ouvert et fermé | `pressRatio`, `releaseRatio` | états inséparables |
| `hold_release` | **tenir puis relâcher** (Slice 07 adaptative, décision 56) : trois pincements tenus `holdPinchMs`, rejoués contre le vrai canal — relâchements prématurés, collés, latence de relâchement | *(aucune : une ligne de séance)* | `barehands_stage_too_few_samples` (aucun pincement tenu) |
| `pinch_secondary` | idem sur le canal pouce-majeur | `secondaryPressRatio`, `secondaryReleaseRatio` | idem |
| `aim` | déplacement de la paume pendant un clic délibéré | (moitié de `travelSlopNorm`) | échéance |
| `drag` | **sous-étape 6A** : un bord ou un coin saisi d'**une** main déplace le cadre d'entraînement | (autre moitié de `travelSlopNorm`) | clic et glissement inséparables, `barehands_stage_scene_unavailable` |
| `resize` | **sous-étape 6B** : **deux** zones distinctes et compatibles redimensionnent le même cadre | *(aucune)* | `barehands_stage_needs_two_hands`, `barehands_stage_scene_unavailable` |
| `drop` | **sous-étape 6C** (Slice 07 adaptative) : la même fenêtre déposée dans une destination — réussite, écart au centre, lâchers avant | *(aucune : une ligne de séance)* | `barehands_stage_too_few_samples` (jamais déposée), `barehands_stage_scene_unavailable` (pas de porte `rect()`) |
| `natural_motion` | **sous-étape 7A** (Slice 03 adaptative, décision 47) : faux appuis, faux clics droits, réveils, cibles prises et curseurs affichés pendant un mouvement ordinaire, en taux par minute d'exposition | *(aucune : des taux de séance)* | `barehands_stage_too_few_samples` (exposition sous `negativeMinMs`), `barehands_stage_no_hand` |
| `aim_no_click` | **sous-étape 7B** : faux appuis, faux clics droits et cibles prises pendant une visée sans pincement | *(aucune)* | idem |

**Sept étapes mesurées, six écrans d'exercice** (Slice 07, décisions 26 et 29).
`drag` et `resize` ne sont plus deux écrans génériques (« déplacez la main vers
la droite », « écartez vos deux mains ») : ce sont les deux **sous-étapes** d'un
seul écran public, « Manipulation de fenêtre », qui partagent un même cadre
d'entraînement. Le vocabulaire persisté ne bouge pas — un profil dit toujours
laquelle des deux a abouti, et c'est ce que la décision 31 demande — mais le
parcours compte désormais **six exercices plus le rapport**, qui devient le
septième écran au lieu de se superposer au dernier exercice.

**Le cadre d'entraînement est le vrai cadre, pas un jouet** (décision 30). Il
n'a aucune géométrie à lui : il porte `.sc-node.sc-window` et
`data-representation="window"`, donc le **vrai** résolveur de cible le collecte
(`.sc-node[data-object-id]`, § 6), le **vrai** `combineCaptures` décide ce que
ses zones produisent (§ 7), et le **vrai** `manipulateBox` / `resizeBySides`
calcule sa boîte en unités de scène. Taille minimale, non-inversion et
suspension quand une main est perdue en découlent, elles ne sont pas réécrites.
Deux zones identiques (`same_zone_rejected`) ou une seule main
(`missing_capture` → `move`) ne produisent donc **pas** de redimensionnement, et
6B ne se solde pas. Deux captures de corps, elles, attrapent le cadre comme toute
fenêtre (25/09/2026, § 7 ci-dessus) : écartées, elles le redimensionnent et 6B se
solde ; menées dans le même sens, elles le translatent (`resize` sans `sized`) et
6B ne se solde pas, puisqu'elle exige un changement de taille.
À l'inverse, un redimensionnement dont les mains s'ouvrent l'une après l'autre
reste un redimensionnement (29/09/2026) : la main restée seule continue en
`move` (décision 19), et le moteur passe ce **dernier** mode à `commit` — il dit
comment borner la dernière boîte, pas ce que le geste a fait. Le cadre
d'entraînement retient donc qu'il a reçu un aperçu `resize` depuis la prise, et
son `commit` vaut `resize` dans ce cas.

Ce qu'il **n'a pas** : d'existence dans la scène. Il vit dans la région
`exercise` de la coque, son monde est un bac à sable
(`JarvisBarehandsCore.createPracticeFrame`) qui intercepte `begin`/`preview`/
`commit`/`cancel` **avant** `JarvisScene.frames`, donc `commitUserGeometry`
n'est jamais appelé pour lui et aucune commande ne part vers Core. Il est absent
de l'état persisté de la scène avant comme après la calibration, ce qu'un test
affirme.

**`barehands_stage_scene_unavailable`, et pourquoi c'est un refus** (Slice 07,
divergence D4). Cette étape est la première du parcours à dépendre de la scène :
elle emprunte son **échelle** (`JarvisScene.frames.viewport()`), seule source
des pixels par unité, parce qu'un geste calibré contre une fausse échelle ne
calibre rien. Scène éteinte, cette échelle vaut `null`, et les deux replis
possibles sont des défauts plausibles : une échelle inventée fait partir le
cadre six fois trop loin (`viewport_unavailable`, § 7), un faux cadre fait
« réussir » une étape qui n'a pas mesuré le vrai geste. L'étape se marque donc
`skipped` — l'utilisateur n'a rien raté — et le rapport nomme la cause au lieu
de la taire.

`reachNorm` et `quality` se dérivent de **toute** la séance, pas d'une étape :
la portée est ce que la main a atteint pendant qu'on lui demandait autre chose.
C'est aussi pourquoi `quality` ne compte pas pour `calibrated` (§ 10) : elle est
écrite dès qu'une image a été vue, donc par une séance qui n'a rien mesuré.

**Une étape porte toujours une échéance, et deux mécanismes la tiennent.**
Elle ne peut donc pas dépendre de la seule couture d'images : le contrôleur ne
tire `deps.onMeasure` qu'en ACTIVE **et seulement s'il a observé une main**, si
bien qu'un utilisateur sorti du cadre coupait la seule chose qui regardait la
montre. L'étape 1 sur 7 restait alors ouverte indéfiniment (mesuré à
200 000 ms, dix fois `stageTimeoutMs`) sous un compteur figé sur « 0 s
restantes », et `barehands_stage_no_hand` était **injoignable dans le scénario
qui porte son nom** — seule une main mal suivie l'atteignait.

1. **Les images** (`feed`), seules capables de construire un enregistrement de
   scalaires (décision 32) ;
2. **une horloge** (`tick`, cadencée à `watchdogMs`), que le parcours ouvre
   dans `start()` et referme dans `stop()`. Elle ne fabrique **pas** d'image :
   un `feed({hands:[]})` de complaisance affirmerait « aucune main » sans rien
   en savoir, et l'écrirait à l'écran. Elle est posée une fois pour tout le
   parcours, donc elle survit à chaque entrée dans une étape, y compris à une
   étape rejouée.

`createCalibration` **refuse de se construire sans `setInterval`/`clearInterval`**,
au même titre que sans `overlay` ou sans `save` : une garantie que chaque
appelant doit se rappeler de respecter n'est pas une garantie, c'est une
convention — la leçon que la Slice 09 a tirée de la croix de sortie.

**Le vocabulaire du rapport est celui de la coque.** `STAGE_STATUS` doit rester
inclus dans `FLOW_STATUS` : depuis la Slice 09 la coque **lève** sur un mot
qu'elle ne sait pas dessiner, donc une huitième issue d'étape ferait tomber le
parcours au moment précis où l'utilisateur attend son rapport. L'inclusion
tenait par coïncidence ; un test la pose.

**Le C ne pose aucun seuil par main, et c'est délibéré** — mais sa bande est
réglable pour le moteur entier (`wakeGapMin`, 28/09/2026) : l'étape la relit
chez le moteur (`wakeOptions()`, essai en cours compris), s'arme dès que
l'écart passe au-dessus du relâchement (un C plus serré que le réglage est
mesuré et dit « trop proches, écart X, réglage Y » au lieu d'attendre), et
range l'écart médian du C comme mesure de séance (`c_pose_gap_palms`, ligne
`ex-N`) — la donnée contre laquelle l'assistant règle `wakeGapMin`. La bande de réveil
(`wakeGapMin`/`wakeGapMax`/`wakeIndexMin`) est lue par le guetteur de veille,
c'est-à-dire **avant** qu'une main ait une identité ou une latéralité : un seuil
par main n'y aurait aucun lecteur, et la décision 28 ne veut qu'un profil
visible. L'étape répond donc à la question que l'utilisateur se pose — « est-ce
que mon C réveille ? » — et sa réponse vit dans le rapport. Elle recalcule la
bande **effective** depuis les défauts du moteur plutôt que de la recopier
(citer 1,35 pour la portée se trompe de 10 %), et elle tient compte du
**gating pouce-majeur** de la Slice 04 : `handPosture` annule toute posture dès
qu'un des deux rapports passe sous `releaseRatio`, donc un C dont le majeur
reste près du pouce marque zéro alors que son écart pouce-index est parfait.
Cette cause est nommée **en premier** et en toutes lettres, parce que
l'utilisateur ne peut pas la deviner et qu'elle rend les deux autres mesures
trompeuses.

**Les réglages du parcours se refusent à la construction, pas au premier
utilisateur qui les rencontre.** Sept combinaisons échouent toutes de la même
façon — en silence, en retombant sur les défauts, ce qui se lit
« l'utilisateur s'y prend mal » : `stageTimeoutMs <= stageHoldMs` (9),
`pressAt >= releaseAt` (10), `travelSlopMin >= travelSlopMax` (11),
`stageMinSamples < 1`, `travelSlopMargin < 1`, plus les trois que le retour de
la Slice 09 a nommées :

- `watchdogMs >= stageTimeoutMs` (**14**, la treizième lue de ce côté-ci) : le
  chien de garde plus lent que l'échéance qu'il surveille laisse « 0 s
  restantes » à l'écran pendant une échéance de plus ;
- `pinchRepeats < 1` (**15**) : l'étape de pincement se solde à la première
  image, avant qu'un seul épisode ait pu se former, et **les deux étapes de
  pincement échouent pour tout le monde** — en accusant l'utilisateur. À zéro, `progress(repeats/0)` vaut en plus `NaN`, donc la
  barre ne dit même plus où on en est ;
- `sampleQualityMin` hors `[0,1]` et `separationMinPalms` hors `]0,1[` : aucune
  image ne passe le filtre dans le premier cas, aucune main ne sépare assez
  dans le second. Même panne universelle et silencieuse.

**Refuser plutôt que raboter.** La dérivation des seuils de pincement
(`deriveEpisodeHysteresis` depuis la Slice 02 adaptative, décision 44) exige
`separationMinPalms = 0,12` entre l'ouvert et le fermé : deux états qu'on ne
distingue pas ne donnent pas un seuil médiocre, ils donnent un seuil qui fait
**clignoter** le contact, donc des clics qu'on n'a pas demandés. De même,
`deriveTravelSlop` exige que le clic le plus agité reste sous le glissement le
plus sage. `pressAt = 0,35` place le seuil d'appui au tiers de la bande : un
pincement **confortable**, pas entièrement fermé, compte déjà.

**Une hystérésis se calibre par paire, ou pas du tout.** Mélanger un seuil
mesuré et un défaut du moteur peut inverser `press < release`, que `options()`
refuse à la construction : une calibration partielle ferait alors **tomber** le
moteur au lieu de le laisser retomber sur ses défauts. La règle est écrite aux
trois étages — le parcours n'écrit que des paires, la page n'applique que des
paires, et le serveur refuse la demi-mesure avec
`barehands_profile_thresholds_incomplete`. **Et la lecture la laisse tomber**,
comme elle laisse tomber une paire inversée : elle ne gardait que la seconde,
si bien qu'un fichier édité à la main ou un profil v1 portant une moitié rendait
`calibrated` vrai et faisait lister par l'onglet un seuil que le moteur, lui,
ignorait — « profil enregistré ≠ profil appliqué ».

**`NaN` n'est ni une mesure ni une absence**, et la lecture tolérante le
laissait passer : `min`/`max` le propagent en silence, le `json` de la
bibliothèque standard l'écrit **et** le relit, et un seuil `NaN` rend toute
comparaison du moteur fausse — donc un pincement qui ne se déclenche jamais,
sans une ligne nulle part. L'écriture le refusait déjà par accident (aucune
comparaison de borne n'est vraie face à lui) ; les deux portes le nomment
maintenant. Même famille que `Number(null)`, et même règle : une valeur fausse
se refuse, elle ne se remplace pas — c'est aussi pourquoi `quality` illisible
rend `null` des deux côtés au lieu d'être posée sur son **plancher** `0`, qui
était une valeur inventée indiscernable d'une qualité mesurée nulle.

**Application, et elle est relisible.** `controller.options()` rend désormais
`hands.{left,right,unknown}.{primary,secondary}.{pressRatio,releaseRatio}` en
plus des cinq valeurs de la Slice 07 : sans cela, « profil enregistré » et
« profil appliqué » n'étaient pas distinguables, et un profil par main est plus
invisible encore, puisque rien à l'écran ne le montre. Les seuils par main
entrent par `deps.handOverrides(handedness, channel)`, que le moteur interroge
pour chaque main qu'il construit **et** quand la latéralité d'une piste change
— sans quoi une main garderait les seuils de la latéralité qu'on lui avait
d'abord prêtée.

**Trois paires dangereuses de plus** (neuvième, dixième, onzième de la tâche),
refusées à la construction de `JarvisBarehandsCalibration.options()`. Elles
échouent toutes de la même façon — en silence, en retombant sur les défauts, ce
qui se lit « l'utilisateur s'y prend mal » :

- `stageTimeoutMs <= stageHoldMs` : l'étape expire pendant que l'utilisateur
  tient la pose. Même espèce que `sleepTimeoutMs <= wakeHoldMs`.
- `pressAt >= releaseAt` : chaque calibration dérive un
  `pressRatio >= releaseRatio` que le contrat refuse — et l'échec se lirait
  « votre pincement n'est pas mesurable ».
- `travelSlopMin >= travelSlopMax` : `clamp` rend la borne basse à tout le
  monde, donc **tous** les utilisateurs reçoivent la même tolérance et
  « calibré » devient indiscernable de « pas calibré ». Même espèce que
  `SETTINGS_BOUNDS` inversé.

**Persistance.** `jarvis/runtime/barehands_profile.py` et
`GET`/`POST`/`DELETE /api/barehands/profile`, sous la clé
`barehands_calibration_profile`. Route et clé **distinctes** de celles des
réglages : un profil n'est pas un choix mais une mesure, il porte son propre
numéro de schéma, et l'écrire ne doit pas revalider les neuf réglages. La forme
du module est reprise de `barehands_test_mode` — `load` tolérant, `apply`
strict à code stable, `describe`, et l'archivage d'un bloc en version étrangère
avant de le remplacer. Une écriture remplace le profil **en entier**,
contrairement aux réglages : fusionner deux séances de mesure sur une même main
sans le dire, alors que la seconde est celle que l'utilisateur vient de juger
nécessaire. Codes de refus :
`barehands_profile_bad_payload`, `barehands_profile_unknown_field`,
`barehands_profile_not_derived`, `barehands_profile_out_of_range`,
`barehands_profile_thresholds_invalid`,
`barehands_profile_thresholds_incomplete`, `barehands_profile_reach_invalid`,
`barehands_profile_handedness_unknown`, `barehands_profile_stage_unknown`,
`barehands_profile_stage_inconsistent`,
`barehands_profile_schema_version_unsupported`.

**Appliquer et effacer sont explicites.** Le parcours montre son rapport et
n'écrit **rien** tant que « Appliquer et enregistrer » n'a pas été pressé ;
quitter (bouton ou Échap) n'écrit rien du tout. Un échec d'enregistrement garde
la coque ouverte avec « Réessayer » — la refermer jetterait une minute de
mesures. « Effacer le profil » (`DELETE`) **retire** le bloc au lieu de le
remplir de nulls, pour que « aucun profil » et « profil vide » se relisent
pareil — et **range** d'abord un bloc en version étrangère sous sa clé
d'archive, exactement comme l'écriture. Il ne le faisait pas : `load` rend un
profil vierge pour une version qu'il ne sait pas lire, donc `calibrated` valait
`False` et le journal annonçait « il n'y avait rien de calibré » **en
détruisant** une calibration écrite par un Jarvis plus récent — l'inverse exact
du constat R6. Le bouton était désarmé pour ce cas, la route et la voix ne
l'étaient pas.

**Décision 30 : aucun apprentissage continu.** La couture `deps.onMeasure` du
contrôleur n'est posée que **pendant** un parcours et retirée à sa fin ; le
contrôleur teste `typeof deps.onMeasure === 'function'` avant de construire quoi
que ce soit, donc hors calibration le budget d'images est exactement celui
d'avant — l'acquis mesuré de la Slice 02 est intact.

#### Les phases d'une étape (Slice 06, décisions 22 à 24, architecture §7)

**« Étape ouverte = test en cours » était faux, et l'Humain l'a refusé mot pour
mot** : *« le flux actuel commence à chronométrer pendant que l'utilisateur
lit. C'est refusé. »* L'échéance de vingt secondes partait à l'affichage du
titre, donc la consigne se lisait avec une montre déjà lancée contre soi — et
quelqu'un qui gardait les mains sur les genoux échouait à une épreuve qu'il
n'avait jamais commencée.

Une étape traverse maintenant quatre phases (depuis la Slice 07 adaptative, décision 56 ; cinq avant, avec `RESULT` et `NEXT`), et **une seule chronomètre** :

| Phase | Ce qui tourne | Échéance de mesure |
| --- | --- | --- |
| `INTRO` | lecture, démonstration, barre de lecture | **aucune** |
| `ARMED` | rien ; l'étape attend l'utilisateur | **aucune** |
| `RUNNING` | mesure, chien de garde, compte à rebours | `stageTimeoutMs` |
| `REVIEW` | la revue : verdict, mesures, décision de l'utilisateur (**remplace `RESULT`/`NEXT`** depuis la Slice 07 adaptative, décision 56 — plus d'avance automatique) | **aucune** |

`createCalibration(...).phase()` rend la phase de l'étape courante, ou `null`
hors étape (récapitulatif, parcours fermé). Elle est publiée parce que
« l'étape est ouverte » et « l'étape mesure » sont devenus deux faits
différents : sans cette porte, un appelant ne pourrait que les deviner.

**Où vit chaque durée.** `introMs` (2 800 ms) est la lecture minimale ;
`resultMs` (1 100 ms) la tenue de la phrase du verdict (elle ne fait plus
avancer le parcours, décision 56) ; `stageTimeoutMs` (20 000 ms) ne
court qu'en `RUNNING`, armé par `overlay.deadline(ms)` au moment de la
transition et retiré (`null`) partout ailleurs. La coque n'affiche donc aucun
compte à rebours tant que rien n'est mesuré : un « 0 s restantes » sous une
consigne qu'on lit serait un mensonge. Et l'échéance part **entière** — trois
secondes de lecture ne retirent pas trois secondes à l'exercice.

`overlay.deadline(ms|null)` est la sixième méthode de la coque (après
`regions/mount/clear/flash/flashing`). Elle existe parce que `step()` pose une
échéance *et* vide la scène : une étape qui n'arme sa mesure qu'au moment de
l'engagement ne peut pas repasser par lui sans effacer la démonstration que
l'utilisateur est en train de regarder. La coque garde la montre, le parcours
dit quand elle part. Une durée nulle, négative ou non finie est refusée
(`RangeError`).

**Le chien de garde garde deux emplois**, tous deux invisibles sans lui : c'est
**lui** qui fait finir `INTRO` (personne ne nourrit une étape pendant qu'on la
lit — les mains sont justement sur les genoux), et c'est lui qui solde une
mesure dont les mains ont disparu. D'où la paire dangereuse n° 17 :
`watchdogMs < introMs`, sans quoi c'est la cadence de la montre qui décide du
moment où l'exercice s'arme.

**Ce qui compte comme « l'utilisateur a commencé ».** Un prédicat par étape,
déterministe, qui ne lit que des scalaires déjà publiés par la couture
`deps.onMeasure` et ne réemploie que des seuils qui existent déjà — `band`
(recalculée depuis les défauts du moteur par `wakeBandOf`) et le seuil
d'immobilité du maintien. **Aucun modèle de geste n'est inventé, aucun
algorithme de reconnaissance n'est touché.**

| Étape | Engage quand | Signal lu |
| --- | --- | --- |
| `neutral` | la main est posée | `stillness >= 0.35` |
| `c_pose` | l'écart pouce-index entre dans la bande de réveil | `gapPalms ∈ [band.gapMin, band.gapMax]` |
| `pinch_primary` | le canal primaire se ferme | `primaryRatio < band.releaseRatio` |
| `pinch_secondary` | le canal secondaire se ferme | `secondaryRatio < band.releaseRatio` |
| `aim` | un pincement pouce-index (décision 28) | `primaryRatio < band.releaseRatio` |
| `drag` | idem | `primaryRatio < band.releaseRatio` |
| `resize` | une main sûre est vue | `hands.length >= 1` |
| `natural_motion` | une main sûre est vue (exiger un geste demanderait le contraire de ce qu'on mesure) | `hands.length >= 1` |
| `aim_no_click` | le jeton est à l'écran (décision 46) | `pointerShown !== false` |

Il faut `engageFrames` images **consécutives** ; une image qui ne qualifie pas
remet le compteur à zéro, donc une main qui passe devant l'objectif
n'accumule pas. Le `c_pose` s'arme sur l'écart seul et **pas** sur le score,
délibérément : exiger le score rendrait injoignable l'échec le plus instructif
de l'étape — un C que le majeur étouffe — puisque l'étape ne démarrerait
jamais. Le `resize` s'arme sur une main et pas deux, pour que
`barehands_stage_needs_two_hands` reste joignable dans le seul scénario qui
porte son nom.

**L'image qui arme n'est pas mesurée.** Le seau part vide à l'entrée en
`RUNNING`, ce qui rend « la mesure commence quand l'utilisateur a commencé »
littéralement vrai — et garde `barehands_stage_no_hand` joignable pour une
étape qui s'arme puis perd ses mains, c'est-à-dire le seul cas où « montrez vos
mains à la caméra » est le conseil utile.

**RÈGLE ZÉRO pendant une phase sans échéance.** La règle interdit un état qui
dure pour toujours *parce qu'un utilisateur ne peut pas distinguer « ça
attend » de « c'est bloqué »*. `ARMED` porte cette distinction autrement :
la démonstration continue de mimer le geste (*ça tourne*), le bandeau de phases
montre « Prêt » allumé et « Mesure » éteint (*quoi*), le compteur de séance de
la coque continue de compter (*depuis combien de temps*), la phrase dit en
toutes lettres que la mesure ne démarre qu'au moment où l'on commence, et trois
sorties restent à l'écran — « Passer cette étape », « Quitter », la croix
permanente, plus Échap (*comment en sortir*). Surtout, `ARMED` **n'est pas un
état de travail** : rien n'y tourne qui puisse se coincer, et la seule chose
qui en sort est un geste de l'utilisateur ou l'une de ses commandes. Y poser
une échéance serait un compte à rebours contre quelqu'un qui n'a rien commencé.

#### Les exercices 1 à 5 et ce qu'ils montrent (Slice 06, décisions 20, 27, 28)

Chaque étape monte sa démonstration dans la région `demo` de la coque, après
`step()` — qui vide la scène — et jamais avant : une main qui survivrait à son
étape ferait faire à l'utilisateur le geste d'une autre consigne. Les postures
viennent **toutes** de `control_center_barehands_hand_art.js` (§15) ; le lien
étape → posture vit dans la calibration, jamais dans le vocabulaire, qui ne
connaît pas les gestes.

| Étape | Postures | Ce qui doit se lire |
| --- | --- | --- |
| Main au repos | `rest` | une main ouverte, immobile |
| Posture de réveil | `wake_c` | **pouce et index seuls** dessinent le C (décision 27) |
| Pincement pouce-index | `pinch_primary_open` ↔ `pinch_primary_closed` | fermer et rouvrir, le majeur dressé hors du geste |
| Pincement pouce-majeur | `pinch_secondary_open` ↔ `pinch_secondary_closed` | même grammaire, index replié, aucun doigt levé |
| Viser et cliquer | `pinch_primary_open` ↔ `pinch_target` | on **pince** la cible, jamais un index tendu (décision 28) |

L'alternation des trois dernières est une **animation CSS**, pas une minuterie :
rien de plus à fermer à la sortie, et `prefers-reduced-motion` l'arrête en
posant les deux postures côte à côte plutôt qu'en supprimant l'information —
figé, un mime ne montrerait qu'une des deux moitiés de « fermer, rouvrir ».
L'invariant n° 1 du vocabulaire (ouvrir et fermer un pincement ne bouge **que**
les deux doigts qui pincent) est ce qui rend l'empilement des deux postures
légitime.

La démonstration est de la **présentation seule** (architecture §8) : elle ne
traverse jamais `feed()`, `KEEP` ne la connaît pas, et rien de ce qu'elle
montre n'atteint un profil.

**L'étape de visée** pose `aimTargets` (3) points répartis sur la surface utile
de la fenêtre (`AIM_SPOTS`, en fractions — la même consigne doit valoir sur un
portable et sur un écran large). Ils n'apparaissent qu'à la **fin de la
lecture** (décision 24) : demander de viser sous une phrase qu'on est en train
de lire, c'est demander de viser avant d'avoir lu. Un seul point est vivant à
la fois (`jf-target`, celui de la coque, qui pulse) ; les autres sont annoncés
en pointillés (`jf-ghost`) et passent au trait plein une fois touchés — le
pointillé dit une région visée, le plein un fait constaté, exactement comme la
mire de `pinch_target` et l'icône d'outil absente de la palette. Rien ne
verdit durablement : le vert reste l'instant d'une reconnaissance (décision 21).

Si l'échéance tombe alors qu'**au moins un** point a été touché, l'étape est
tenue pour réussie : un déplacement de clic a bien été mesuré, et le déclarer
raté ferait retomber la tolérance clic/glissement de quelqu'un qui a
correctement cliqué sur le défaut d'usine. Les règles de repli ne changent pas
pour autant — une visée sans **aucun** clic échoue exactement comme avant, et
une étape ratée laisse toujours ses clés nulles (décision 31).

**Deux feuilles de style, deux propriétaires.** `jarvisFlowStyle` habille la
coque, qui ne sait rien du parcours qu'elle porte — c'est ce qui permet au
tutoriel de la réutiliser telle quelle. `jarvisFlowStepsStyle`
(`DOM.flowStepsStyleId`) habille les démonstrations, le bandeau de phases et le
champ de cibles, qui sont de la calibration et d'elle seule. Les fondre ferait
entrer les gestes dans la coque par la bande.

**Ce que `createCalibration` exige en plus depuis cette slice** : `document`
(le parcours dessine) et `control_center_barehands_hand_art.js` inséré avant
lui. Les deux sont refusés absents à la construction (`RangeError`), comme la
coque et l'horloge : une calibration qui s'ouvrirait sans eux montrerait une
consigne écrite au-dessus d'un centre vide, et « formez un C » ne dirait jamais
lequel.


## 11. Adaptateurs

Seul étage qui connaisse un traqueur ou l'expérience actuelle.

- `adapters.MEDIAPIPE_LANDMARK` — table d'indices, pas un contrat ; un autre
  traqueur apporte la sienne.
- `adapters.handFrameFromMediapipe(result, meta)` — résultat MediaPipe →
  `HandFrame`. `meta.trackIds` est le crochet par lequel la Slice 03 impose son
  identité persistante — **y compris `0`** ; `createHandTracker().update()`
  rend ces identités sous `trackIds`, alignées sur `result.landmarks`, trous
  compris. Sans elle, la latéralité sert
  d'identifiant de repli, comme aujourd'hui. Une main aux points incomplets
  est ignorée, pas devinée. Une **troisième** main se refuse
  (`barehands_too_many_hands`) au lieu d'être tranchée en silence :
  l'adaptateur et `createHandFrame` appliquaient deux politiques opposées au
  même événement, et la seconde main disparue n'aurait laissé aucune trace.
- `adapters.pointersFromCoreTokens(tokens, allocator)` — jetons de
  `JarvisBarehandsCore.createHandTracker()` → `{handTrackId, slot, pointerId,
  pointerType, isPrimary, x, y, channel, phase, progress}`. C'est le chemin de
  compatibilité : l'expérience de clic garde sa forme, chaque main y gagne son
  identité.
  - **`allocator` est obligatoire** (`barehands_allocator_required`). Il
    était optionnel, et un allocateur neuf à chaque image donne la fente 0 à
    qui passe en premier cette image-là : les deux mains échangent leur
    `pointerId` en plein glissement, sans que rien ne le dise. L'appelant
    tient un `createSlotAllocator` pour toute la durée de vie de la session —
    c'est ce que fait `createInteraction` dans
    `control_center_barehands.js`.
  - Un jeton **sans `token.id`** lève `barehands_hand_track_id_missing`. Il
    occupait auparavant la fente 0 sous une clé fantôme que `retain` ne
    pouvait pas évincer : la main suivante repartait à `9002`, et la garantie
    de compatibilité de ce contrat était perdue définitivement, en silence.
- `adapters.motionFromCoreToken(token)` — jeton de `createHandTracker()` →
  `createMotionSample` (§3 bis). Même rôle que `pointersFromCoreTokens` pour
  l'identité de pointeur : le moteur garde sa forme de travail, le contrat
  possède celle qui traverse les Slices. `x`/`y` prennent la position
  **filtrée** du jeton, pas son `x` d'affichage, qui se reporte sur l'ancre
  de visée pendant un pincement.

## 12. Canal de commandes du cerveau (décision 6, Slice 12)

Seule section sans `§` d'architecture : elle n'existait pas au découpage. Le
constat **F1** de la Slice 00 a montré que la décision 6 (« le bouton
d'interface **et la voix** activent/désactivent Bare Hands ») n'avait aucun
substrat — ni registre de commandes vocales, ni routeur d'intention, et une
surface Realtime sans aucun outil en `continuous_brain` (Décision 34). Le
chemin réel d'une commande vocale est donc :

```
parole → cerveau (CLI Claude) → outil MCP `jarvis-barehands`
       → POST /api/barehands/commands (Control Center)
       → long-poll de la page → window.JarvisBarehands → reçu
```

**Vocabulaire**, fermé des deux côtés (`jarvis/domain/barehands_command.py`
pour les noms, `control_center_barehands_commands.js` pour ce qu'ils
déclenchent ; test de parité) :

| Commande | Outil du cerveau | Point d'entrée de la page | États de fin acceptés | Aujourd'hui |
|---|---|---|---|---|
| `activate` | `barehands_activate` | `JarvisBarehands.activate()` | `active` | vivant |
| `deactivate` | `barehands_deactivate` | `JarvisBarehands.sleep()` | `sleep` **ou** `off` | vivant |
| `calibrate` | `barehands_calibrate` | `JarvisBarehands.calibrate()` | — (confirmation) | **vivant** (Slice 08) |
| `tutorial` | `barehands_tutorial` | `JarvisBarehands.tutorial()` | — (confirmation) | **alias déprécié** vers la calibration (Slice 07B, § 13) |
| `exit_overlay` | `barehands_exit_overlay` | `JarvisBarehands.exitOverlay()` | — (confirmation) | **vivant** (Slice 09) |
| `test` | `barehands_test` | `JarvisBarehands.benchmark()` | — (confirmation) | **vivant** (Slice 10 adaptative) : ouvre l'écran d'accueil du Tester par la porte de son bouton, sans run ni réglage |

**Un ensemble d'états de fin, pas un état unique.** `sleep()` ne fait rien hors
d'`ACTIVE` : depuis `off` — l'état de **tout onglet fraîchement ouvert** — la
page reste en `off`. Exiger `sleep` faisait de « mets les mains en veille » un
refus `barehands_lifecycle_refused`, dont la phrase rendue au cerveau accuse la
caméra ; personne n'avait touché la caméra, la main ne tournait simplement pas.
« Ne pilote plus » est vrai en `sleep` comme en `off`, donc les deux sont
acceptés et rien à faire se dit `duplicate`. `error` n'est **pas** accepté :
là, quelque chose est cassé, et c'est le seul cas où la phrase sur la caméra
dit la vérité. `duplicate` est choisi sur « l'état n'a pas changé », pas sur
« l'état vaut la cible ».

Ce sont **exactement** les points d'entrée du bouton : `#barehandsWake` appelle
`setAwake`, et `JarvisBarehands.activate`/`sleep` *sont* `setAwake(true/false)`.
Conséquence visible et testée : une commande vocale redessine le panneau
Expérimental, parce que `setAwake` finit par `refreshPanel()`.

**Quatre portes de la surface restent délibérément hors de la table.**
`enable`/`disable` : non parce que l'interrupteur appartiendrait à
l'utilisateur — il ne lui appartient plus —, mais parce que ce canal transporte
le **cycle de vie** (veille, réveil, parcours) et que l'interrupteur maître est
un **réglage**. Le cerveau le lit et l'écrit par le serveur MCP de réglages, qui
passe par `GET`/`POST /api/barehands` sur la clé `barehands_test_mode.enabled`,
appliquée à chaud. Ce qu'il faut savoir avant d'écrire, et que le cerveau peut
dire à l'utilisateur, tient dans une **asymétrie mesurée** : éteindre prend
effet tout de suite — le courtier de commandes relit le réglage à chaque appel
et refuse `barehands_disabled` (409) —, tandis qu'**allumer** ne fait pas
apparaître les outils `jarvis-barehands` dans la session en cours, parce que les
arguments `--mcp-config` sont figés au lancement du CLI ; ils n'arrivent qu'au
prochain (re)démarrage du cerveau. Éteindre par la voix lui retire donc, tout de
suite, l'outil qui vient de servir : c'est une conséquence à annoncer, pas un
motif de refus. `settings` et `tool` : la QA de la Slice 07 a mesuré que `tool('scissors')` normalisait vers
`pointer`, enregistrait, n'affichait rien et **rendait un succès**, ce qui
rendait le refus serveur `barehands_tool_unknown` inatteignable par la page.
**La porte est réparée depuis** (elle refuse un nom inconnu avant de
normaliser, §9), et la décision tient quand même : la défense en profondeur
voulue par la Slice 12 — un canal qui ne transporte que ce qu'il sait vérifier
— ne dépend pas de la solidité de la porte d'en face. Une commande d'outil
n'entrera ici que quand elle aura son propre refus et son propre reçu.

**Issues et codes.** Un reçu porte `outcome` (`applied` | `duplicate` |
`refused`) et le `lifecycle` **relu après l'appel** — jamais l'état demandé.
Les reçus de `activate` / `deactivate` portent en plus, quand la page le sait,
`target` (`symphonia` | `control_center`) : où la main agit après la commande
(§ 18), relu chez `JarvisBarehandsRemote.target()`. Facultatif et fermé
(`parse_receipt` refuse un autre nom ; absent, rien n'est inventé) ; c'est ce
que la capacité `barehands` du PA rend (`docs/symphonia-assistant-mode.md` § 10).
Les codes de refus de la page sont une liste fermée, refusée côté serveur si
elle s'en écarte :

| Code | Sens |
|---|---|
| `barehands_flow_absent` | le point d'entrée n'existe pas dans cette version |
| `barehands_flow_unconfirmed` | le parcours a été appelé et n'a **pas confirmé** |
| `barehands_lifecycle_refused` | l'état visé n'a pas été atteint (caméra, erreur) |
| `barehands_command_unknown` | la page ne connaît pas ce nom de commande |
| `barehands_flow_busy`, `barehands_calibration_disabled`, `barehands_calibration_lifecycle_off`, `barehands_calibration_no_camera`, `barehands_benchmark_unavailable`, `barehands_benchmark_lifecycle_off`, `barehands_benchmark_no_camera` | (Slice 10 adaptative, décision 71) la **porte d'entrée** d'un parcours a refusé en le disant : son code et sa phrase voyagent tels quels (`FLOW_GATE_CODES`, miroir JS ↔ Python) ; tout autre refus de parcours reste `barehands_flow_unconfirmed` |

**Commandes de calibration** (tâche adaptative, Slice 06) : neuf commandes
de plus, du même nom que leurs outils (`calibration_*`), avec une charge utile
bornée et un reçu structuré fermé par commande, sur le même transport et sous
les mêmes garanties — § 17, décisions 50 et 54. Les commandes de cycle de vie
ci-dessus gardent leur reçu (≤ 1 Ko, sans charge utile ni résultat).

Côté serveur : `barehands_disabled` (409), `barehands_command_unknown` (400),
`barehands_command_busy` (409), `barehands_no_visible_page` (504),
`barehands_unknown_command` (404), `barehands_command_expired` (410),
`barehands_command_cancelled` (503), `barehands_bad_request` (400),
`barehands_bad_receipt` (400), `barehands_forbidden_origin` (403) ; côté outil,
`barehands_channel_unreachable`. `barehands_command_expired` a **deux** emplois,
et c'est la même panne vue de deux bouts : 504 pour le cerveau dont la commande
a échu chez une page qui l'avait prise, 410 pour la page dont le reçu arrive
après l'échéance alors que la commande est encore en place (course étroite ; le
reçu tardif ordinaire reçoit 404, la commande ayant déjà quitté la place).
Chaque refus HTTP porte son code dans le corps **et** dans
`X-Jarvis-Error-Code` : le corps est ce qu'un humain lit, l'en-tête ce que le
serveur MCP lit sans analyser une phrase française.

**Un appel qui ne lève pas n'est pas une preuve.** Pour `activate`/`deactivate`
la preuve est l'état relu (`lifecycle()`), parce qu'il en existe un ; `setAwake`
avale ses erreurs dans `view.error` et ne rejette jamais, donc son retour ne dit
rien. Pour un parcours, il n'y a pas d'état observable : il doit **confirmer**
en résolvant `true` ou `{ok:true}`, sans quoi c'est `barehands_flow_unconfirmed`.
Les Slices 08 et 09 héritent de ce contrat — c'est le prix d'entrée pour être
annoncé à l'utilisateur.

**Transport.** Échéance **3 s** (`COMMAND_DEADLINE_S`), plus courte que les 5 s
d'une capture de scène : une capture doit dessiner et téléverser une image, une
commande n'a qu'à traverser un long-poll déjà ouvert. En face, la commande naît
d'une phrase prononcée et le cerveau bloque dessus pendant que la conversation
attend — une commande qui s'exécute quatre secondes après que l'utilisateur est
passé à autre chose est pire qu'un refus. Une commande à la fois ; identifiant
aléatoire à **usage unique**.

**Remise exclusive : une commande, une page.** Le premier long-poll qui la
demande l'emporte ; tout autre onglet reçoit `{"command": null}` et ne la voit
jamais. Ce n'est pas une limite de cadence — la version initiale rationnait la
redistribution à une par seconde sous une échéance de trois, donc une commande
partait jusqu'à **trois** fois, chaque onglet servi appelait le point d'entrée,
et seul le premier reçu était accepté : pour `activate` c'était inoffensif, pour
`tutorial`/`calibrate` deux parcours démarraient et le cerveau n'en voyait
qu'un. Ce qui est perdu en échange est nommé plutôt que caché : une remise qui
n'arrive pas à destination n'est plus rattrapée, et le cerveau l'apprend comme
telle.

**Deux échéances, deux causes, et `deliveries` les sépare.** `deliveries: 0` :
aucun long-poll n'a emporté la commande, donc `barehands_no_visible_page`, et la
phrase (fenêtre fermée, onglet caché, page pas chargée) est vraie.
`deliveries: 1` : une page l'a prise et n'a pas rendu son reçu — typiquement
l'invite d'autorisation caméra du navigateur, qui tient `activate()` bien
au-delà de trois secondes — donc `barehands_command_expired`, et la phrase dit
que l'issue est **inconnue** : ni « c'est fait », ni « ça a échoué ». Le code
unique d'avant envoyait l'utilisateur chercher une fenêtre qu'il avait sous les
yeux.

**Porte, et inertie.** Éteint, il n'y a ni serveur MCP ni consigne système (le
cerveau ne sait pas que ces outils existent), la route refuse
`barehands_disabled` **avant** toute attente, et la page n'ouvre aucun
long-poll. L'interrupteur voyage par `/api/status` (`barehands.enabled`), le
seul battement déjà permanent de la page : **aucune minuterie n'est ajoutée**.
La boucle ne vit que pendant que l'interrupteur est vrai *et* que l'onglet est
visible — un onglet caché ne doit pas prendre une commande qu'il ne peut pas
honorer, et le serveur dira « aucune page visible », ce qui sera vrai.

**Journal** (`runtime/trace.jsonl`, `code` stable dans `data`, identifiant court
commun à toutes les lignes d'une même commande) : `barehands.command_requested`,
`barehands.command_delivered`, `barehands.command_applied`,
`barehands.command_applied`, `barehands.command_expired`,
`barehands.command_abandoned`, `barehands.receipt_refused`, plus
`barehands.tool` / `barehands.tool_failed` et `barehands.server_started` /
`barehands.server_stopped` côté serveur MCP.

**Un événement, un `kind`.** Trois refus de natures différentes partageaient
`barehands.command_refused` avec trois formes de `data` : filtrer la trace
dessus mêlait les refus de transport aux refus de la page. Ils sont séparés —
`barehands.command_disabled` (l'interrupteur est éteint),
`barehands.command_busy` (une autre commande est en vol) et
`barehands.command_refused`, qui ne désigne plus que **la page a dit non**.

**L'identifiant court traverse les deux moitiés.** Il est dans le corps de la
réponse 200 **et** dans le corps d'erreur des refus qui concernent une commande
née, donc `barehands.tool` et `barehands.tool_failed` le portent : la moitié MCP
de la trace se recolle à la moitié courtier autrement que par adjacence de
dates. Un reçu à identifiant **hors forme** laisse lui aussi sa ligne
(`id: null`, `id_chars`) : sans elle, l'attaque la plus grossière était la seule
invisible, alors qu'un identifiant bien formé mais forgé se voyait.

## 13. Tutoriel — retiré, et ce qui reste de son nom (décisions 10 et 17, Slice 07B)

> **Il n'y a qu'un parcours guidé : la calibration.** Le tutoriel séparé a été
> retiré. Son module (`control_center_barehands_tutorial.js`, dix étapes) est
> **supprimé**, son insertion dans la page aussi, et aucun global ne le publie
> plus. Ce n'est pas une désactivation : il n'existe plus de code capable de
> construire une seconde surimpression, ce que l'architecture §9 exige en
> toutes lettres — « ne jamais garder deux parcours ». Une coquille de
> compatibilité qui aurait gardé `createTutorial` aurait laissé la seconde
> machine à états **constructible**, c'est-à-dire vivante.

Ce que la Slice 09 avait construit ici — dix étapes, la liste blanche
d'observation, `assertTeachingOnly`, les deux paires dangereuses, le
récapitulatif — est parti avec le module. La calibration (§ 10) enseigne
désormais : six exercices et un rapport, et ses cinq premiers montrent le geste.

### L'alias déprécié

**Le nom `tutorial` reste au vocabulaire**, et cela relève d'un arbitrage, pas
d'un oubli. Il est miroité sous une assertion de parité qui tourne **au
chargement du module** en trois endroits :

| Fichier | Table |
|---|---|
| `jarvis/runtime/control_center_barehands_commands.js` | `ENTRY_POINTS`, `COMMANDS` |
| `jarvis/domain/barehands_command.py` | `COMMANDS` |
| `jarvis/runtime/barehands_mcp.py` | `TOOL_NAMES`, `TOOL_COMMANDS`, assertion en fin de module |

Le retirer est une rupture coordonnée sur trois fichiers plus leurs tests, et
une désynchronisation fait **échouer l'import** du serveur MCP. L'alias tient le
contrat *et* l'exigence produit : une seule surface visible.

**Il ouvre la calibration, et il le dit.** Le canal rapporte ce que la page
constate, jamais ce qu'on lui a demandé (§ 12) ; un alias qui rendrait `{ok:true}`
nu ferait dire à JARVIS « j'ai lancé le tutoriel » devant une calibration.
`JarvisBarehands.tutorial()` décore donc la confirmation de `startCalibration()`
de `{deprecated:true, reason}`, où `reason` est :

> Commande dépréciée : le parcours de tutoriel a été retiré, c'est la
> calibration qui a été ouverte.

**Un reçu de succès peut désormais porter un `reason`.** Jusqu'ici il ne portait
que la cause d'un refus. Aucun contrat n'a eu à bouger : `parse_receipt` ne
réservait `code` qu'aux refus et acceptait déjà `reason` pour toute issue. Le
canal **recopie** cette phrase, bornée à 200 caractères comme
`MAX_REASON_CHARS` ; il n'en fabrique aucune, et un parcours muet laisse
`reason` nul. Le courtier la renvoie dans son corps 200, et `barehands_mcp` la
colle à sa phrase d'issue : le cerveau lit *« Fait. Commande dépréciée : … c'est
la calibration qui a été ouverte. »*

**Il réveille, contrairement à l'ancien `startTutorial()`.** Celui-ci ne
réveillait délibérément pas : sa première étape *était* le geste de réveil.
Cette étape n'existe plus, et ce qui s'ouvre maintenant est une calibration, qui
ne peut rien mesurer sans voir des mains. Garder la non-veille protégerait une
garantie sans objet et ferait refuser `barehands_calibration_no_camera` à toute
commande vocale `tutorial`.

**Ses refus gardent le nom de ce qui a refusé** —
`barehands_calibration_disabled`, `barehands_calibration_lifecycle_off`,
`barehands_calibration_no_camera` — parce que c'est la calibration qui a refusé.
Les renommer en `barehands_tutorial_*` cacherait lequel des parcours a échoué.
Un refus n'est **pas** décoré : seule une confirmation porte la dépréciation.

L'outil MCP `barehands_tutorial` garde son nom et change sa description : elle
annonce la dépréciation, nomme `barehands_calibrate` comme l'outil à préférer,
et prévient que les refus portent des codes en `barehands_calibration_*`.

Plan de retrait complet et conditions de suppression :
`docs/legacy/barehands-tutorial-retirement.md`.

### `tutorial_seen` : champ de compatibilité

Le réglage persisté (§ 9, `SCHEMA_VERSION = 2`) **reste au schéma et n'est plus
écrit par personne**. Il ne dit plus que « cet utilisateur avait traversé
l'ancien tutoriel avant son retrait », et rien ne le lit pour décider quoi que
ce soit — il ne déclenchait déjà aucun lancement automatique. **Sa case
« Tutoriel déjà vu » a quitté l'onglet** : une case qui interroge l'utilisateur
sur l'achèvement d'un parcours qui n'existe plus n'est pas un réglage.

Le supprimer exigerait de monter `SCHEMA_VERSION` **et**
`SETTINGS_SCHEMA_VERSION` dans le même changement, et ferait refuser
`validate()` (« champ inconnu ») sur toute sauvegarde venue d'une page ouverte
avant le déploiement : une panne réelle, à 400, pour gagner un booléen inerte.
C'est le même arbitrage que pour la commande, et il tombe du même côté.

### Les points d'entrée qui subsistent (§ 12)

| Porte | Rend | Refus |
|---|---|---|
| `JarvisBarehands.tutorial()` | ce que `calibrate()` rend, plus `{deprecated:true, reason}` | ceux de la calibration, sous leurs propres codes |
| `JarvisBarehands.exitOverlay()` | `{ok:true, flow, closed:true}` ; `{ok:true, flow:null, closed:false, already:true}` si rien n'était ouvert | — |
| `JarvisBarehands.tutorialState()` | `{retired:true, replacedBy:'calibration', running:false, seen}` | — |
| `JarvisBarehands.measuring()` | `true` si la couture `deps.onMeasure` du contrôleur est posée, donc si une **calibration** mesure | — |

`tutorialState()` est **gardé** parce que la surface est gelée : retirer un
membre apprendrait moins à son appelant qu'une réponse honnête. Sa **forme**
change, et c'est le point : `installed:false`, `steps:0` et `observed:0` se
liraient comme une panne d'insertion, alors que la vérité est un retrait. C'est
« un refus codé plutôt qu'un défaut plausible » appliqué à un accesseur public.
Aucun code de production ne le lit — la Slice 09 affirmait que le canal de
commandes l'utilisait, ce qui était faux : le canal ne lit que `lifecycle()` et
les méthodes de sa table.

`exitOverlay()` **confirme même quand rien n'était ouvert**, et c'est le
raisonnement de `deactivate` au § 12 : ce que l'appelant demande est qu'il n'y
ait pas de surimpression, et il n'y en a pas. Répondre « non » ferait dire à
JARVIS que ça n'a pas marché devant un écran qui montre l'état demandé.
**Et « rien n'a changé » se dit `duplicate`.** Un parcours n'a pas d'état
relisible (pas de `targets`), donc sa **confirmation** est le seul endroit où la
distinction puisse voyager : le canal lit `already === true` et rend `duplicate`
au lieu d'`applied`. Sans cela JARVIS disait « je l'ai ouvert » à qui redemandait
devant une coque déjà ouverte, et « je l'ai fermée » devant un écran où il n'y
avait rien. Seul le drapeau `already === true` compte ; une valeur vaguement
vraie reste `applied`. Le champ `closed` garde son sens : ce que la page a fait.

### Une commande vocale se voit à l'écran

Issue R13 de la Slice 12, refermée à la Slice 09 et **toujours en vigueur**. Le
canal remet son reçu à la page (`deps.onReceipt` ; `channel.last()` le republie,
`state().last` garde sa forme), et `JarvisBarehands.voice.record(entry)` le
dessine sur trois surfaces, parce qu'aucune seule ne suffit : la **coque** quand
un parcours est ouvert — elle est au-dessus des toasts (`z-index` 2147482000
contre 70), donc c'est la seule qu'on regarde —, un **toast** panneau fermé, qui
est le cas ordinaire d'une commande vocale, et une **ligne du panneau
Expérimental** qui survit au toast et porte l'heure, le nom, l'issue, le code du
refus et le cycle de vie relu. `JarvisBarehands.voice.last()` la rend à la
console.

## 14. Enregistrement, rejeu et mesures (architecture §12, décision 32, Slice 10)

> **Rendre Bare Hands réglable par des faits.** Jusqu'ici un seuil se changeait
> à l'estime : on refaisait le geste, on disait « c'est mieux », et personne ne
> pouvait comparer deux réglages autrement qu'en les revivant. Une séance
> enregistrée une fois se rejoue autant qu'on veut, sous autant de
> configurations qu'on veut, et rend des **nombres comparables**.

`jarvis/runtime/control_center_barehands_recorder.js`
(`window.JarvisBarehandsRecorder`). Inséré après le tutoriel, avant le
pointeur. Miroir serveur : `jarvis/runtime/barehands_trace.py`. Pilote de rejeu :
`jarvis/runtime/barehands_replay.py`. Diagnostic du Test Lab :
`barehands.input_quality` (`jarvis/testlab/official/barehands/`).

### Ce qu'une trace contient — et ce qu'elle ne contient pas

**Aucun point de main. Aucune image. Aucune vidéo. Aucun identifiant.**

La Slice écrivait pourtant « schéma de trace contenant horodatages, **points de
main**, latéralité/confiance, points bruts et filtrés, vitesse/immobilité, états
de geste et de pincement, candidates de cible, captures et issues ». Huit de ces
neuf éléments sont des scalaires dérivés que le contrôleur produit déjà
(§10, couture `deps.onMeasure`). Le neuvième — les vingt et un points d'une
main — est une **reconstruction de la main de l'utilisateur**. Il n'est pas
enregistré, et l'argument est en trois points :

1. **Aucun rejeu nommé par la Slice n'en a besoin.** Le filtre se nourrit de
   `rawX`/`rawY` et d'un horodatage ; l'hystérésis de pincement
   (`createPinchChannel`) d'un **ratio** scalaire ; le résolveur d'une position
   et de rectangles. Aucun des trois ne reçoit de points dans le moteur réel.
   Les points ne serviraient qu'à dériver des traits qui n'existent pas encore,
   c'est-à-dire à changer l'extracteur — hors périmètre de la Slice.
2. **La décision 32 dit « seulement des paramètres dérivés et des mesures de
   qualité ».** Un tableau de points n'est ni l'un ni l'autre.
3. **Et la garantie ne serait pas tenable par intention.** Un enregistreur qui
   *pourrait* recevoir des points n'a besoin que d'une Slice distraite.

Trois mécanismes le tiennent, qui ne se doublent pas — les mêmes que la
Slice 08, dans le même ordre :

- **Une couture qui réduit avant que l'enregistreur ne voie quoi que ce soit.**
  Il est nourri par `deps.onMeasure`, qui a déjà réduit l'image à un
  enregistrement de scalaires. Il ne reçoit pas de points parce qu'il n'en a
  jamais eu : `createRecorder` n'accepte qu'une **liste blanche** de six
  dépendances (`options`, `now`, `log`, `onStop`, `setTimeout`, `clearTimeout`)
  et refuse tout autre nom avec `barehands_trace_cannot_carry_raw_input`.
- **Une liste blanche qui reconstruit clé par clé.** `readFrame`, `readHand`,
  `readCandidate`, `readEvent`, `readGesture`. Ce que le schéma ne nomme pas
  n'atteint jamais la trace — pas parce qu'on le refuse, parce qu'on ne le
  recopie pas. Elle est **idempotente** : une trace relue du disque ou rejouée
  repasse par elle et en ressort identique, sans quoi la géométrie d'une
  candidate (envoyée dans `boundsPx`, stockée à plat) et `onObject` (envoyé
  comme `objectId`, stocké en booléen) disparaîtraient au second passage.
- **Une garde de forme au chargement du module**, pilotée par le schéma :
  `assertDerivedOnly` présente à **chaque clé** de **chaque forme** une suite de
  points, une image en base64 et un objet libre, et porte ses **jumelles bien
  formées** qu'aucun lecteur ne peut refuser en chemin (leçon de la reprise de
  la Slice 08). Refusée, le module **ne s'installe pas** ; la levée est
  contenue, comme au § 13.

Deux réductions de plus : `handTrackId` devient une **fente** (`slot`, 0 ou 1),
et une candidate garde sa géométrie et trois mots de vocabulaires fermés —
jamais son `objectId`, jamais son libellé.

> **`slot` n'a qu'un sens dans ce dépôt, et c'est celui du § 6** : la voie
> stable d'une main, attribuée par `createSlotAllocator` — « une main garde sa
> fente tant qu'elle vit ; une fente libérée est réutilisée ». `traceFrame`
> appelle `interactionView.slotOf(handTrackId)`, le même allocateur que les
> fentes de pointeur et que les évènements de pincement ; l'enregistreur lit la
> fente **portée** et n'a jamais connaissance de `handTrackId`.
>
> Ce paragraphe a décrit un temps une correspondance qui n'existait pas :
> l'enregistreur numérotait les mains par leur **rang dans le tableau de
> l'image**. Le traqueur renumérotant ses mains dès que l'une sort du cadre, la
> fente changeait alors de main en cours de séance — et la voie 0, qui porte
> l'historique du filtre d'une main, se faisait nourrir les coordonnées de
> l'autre. Le mot `slot` voulait donc dire « voie stable » au § 6 et « rang de
> l'image » ici : deux sens pour un mot, exactement ce que ce module interdit
> ailleurs pour `p95`. Un même enregistrement mesurait jusqu'à cinq fois pire
> selon **laquelle** des deux mains quittait le cadre.
>
> La trace d'or ne pouvait pas l'attraper : sa main gauche occupe la fente 0 sur
> ses 225 images. `test_a_hand_keeps_its_lane_when_the_other_leaves_the_frame`
> exerce la perte et le retour, et compare les deux attributions sur les mêmes
> images.

Pour la candidate, son `kind` passe par un vocabulaire
**fermé à nous** (`TRACE_KINDS`), parce que le contrat le laisse en texte libre
(§6) et qu'un type libre est la porte par laquelle un libellé entrerait ; ce qui
n'y est pas devient `other`. Un test de parité le compare à
`JarvisBarehandsTarget.KINDS`.

| Niveau | Clés |
|---|---|
| trace | `schema`, `schemaVersion`, `startedAt`, `durationMs`, `stoppedBecause`, `viewport`, `observedFrames`, `droppedFrames`, `frames` |
| image | `t` (**relatif** au début), `lifecycle`, `hands`, `candidates`, `events`, `gestures` |
| main | `slot`, `handedness`, `primaryRatio`, `secondaryRatio`, `primaryConfidence`, `secondaryConfidence`, `primaryWorldRatio`, `secondaryWorldRatio`, `cPose`, `closure`, `gapPalms`, `indexReachPalms`, `palmNorm`, `rawX/Y`, `filteredX/Y`, `palmX/Y`, `quality`, `stillness`, `speedPxPerSec` |
| candidate | `ref`, `kind`, `region`, `representation`, `actionable`, `x`, `y`, `w`, `h` |
| issue | `type`, `channel`, `onObject` (**booléen**), `axes` (**compte**) |
| geste | `name`, `phase`, `suppressed` |

### Et l'utilisateur le sait

RÈGLE ZÉRO, appliquée à une fonctionnalité qui observe : ce qui observe sans le
dire est ce que personne n'accepte. L'enregistrement est **éteint par défaut**,
ne s'allume que par le bouton « Enregistrer une séance… » de l'onglet
Expérimental ou par `JarvisBarehands.record.start()` — la **même** porte —, et
la section dit en permanence qu'il tourne, combien d'images il a retenues sur
combien vues, depuis combien de temps, dans combien de temps il s'arrêtera, et
ce qu'il ne retient pas. Le bouton « Arrêter » est la sortie.

**Il finit toujours**, de trois façons, et chacune le dit : `asked` (le bouton),
`deadline` (l'échéance, armée par `setTimeout` et **indépendante des images** :
une caméra figée laisserait sinon l'enregistrement en cours pour toujours) et
`max_frames` (le plafond, qui **arrête** au lieu de tronquer en silence — une
trace coupée sans le dire se relit comme une séance courte).

**Deux paires dangereuses de plus** (quinzième et seizième de la tâche),
refusées à la construction :

- `sampleEveryMs >= maxDurationMs` : l'enregistrement dure son temps et rend une
  seule image ; chaque mesure du rejeu serait nulle ou dégénérée et le banc
  d'essai accuserait une configuration là où rien n'a été mesuré ;
- `maxFrames` sous ce que l'échéance annoncée réclame : l'écran promet deux
  minutes, le plafond tombe au bout de vingt secondes. Même espèce que
  `watchdogMs >= stepTimeoutMs` : le budget accordé doit couvrir le temps exigé.

### Ce que cela coûte quand personne n'enregistre : rien

La couture de mesures est **posée sur les dépendances du contrôleur**, pas dans
une branche qu'il évaluerait. Elle a deux consommateurs depuis cette Slice — la
calibration et l'enregistreur —, tenus par un **registre nommé** :
`openMeasureSeam(nom, sink)` / `closeMeasureSeam(nom)`. Deux propriétaires d'une
clé unique auraient fait qu'arrêter l'un arrête l'autre : fermer une
surimpression aurait coupé une séance en cours sans que rien ne le dise.
`JarvisBarehands.measureSeam()` relit **qui** écoute ; sans cette lecture,
« l'enregistreur écoute » et « quelqu'un a fermé la couture sous lui »
s'écrivent pareil.

Hors enregistrement **et** hors calibration, la clé n'existe pas : le contrôleur
ne construit aucun enregistrement de scalaires, et le budget d'images est
exactement celui d'avant. Un test le mesure sur le vrai contrôleur.

### Le rejeu

`JarvisBarehands.record.replay(trace, config)` et `.compare(trace, configs)`
côté console ; `python -m jarvis barehands-replay <trace> --config NOM=JSON …`
côté terminal ; `barehands_replay.compare()` côté code.

**Il ne réimplante rien** : les moteurs du rejeu sont `createPointerFilter`,
`createPinchChannel` et `createTargetResolver` du bloc pur, reçus par
`deps.core`. Un rejeu qui referait le filtre dans son coin mesurerait sa propre
copie, et le jour où les deux divergeraient c'est le banc d'essai qui aurait
raison contre le produit. C'est aussi pourquoi le pilote Python **appelle node**
au lieu de traduire : une traduction est une seconde implantation.

**Déterminisme** : ni horloge, ni hasard, ni réseau, ni DOM — il lit les
horodatages de la trace. Deux exécutions rendent des nombres identiques, ce
qu'un test affirme en les comparant sérialisés.

**Quatre axes**, fermés et publiés (`REPLAY_AXES`) : `filter`, `thresholds`,
`assistance`, `resolver`. Un axe inconnu est **refusé** : accepté, il serait une
configuration sans effet, et deux colonnes identiques se liraient « ce réglage
ne change rien » au lieu de « ce réglage n'a pas été appliqué ».

**Une version inconnue se refuse** (`barehands_trace_version_unsupported`),
elle ne se devine pas : devinée, elle rendrait des nombres sans rapport avec ce
qui a été enregistré — et ils seraient crus, parce qu'ils ont la forme de
mesures.

### Les mesures

Douze, toutes des **faits** : un compte, un quantile ou un rapport de comptes.
Rien n'est pondéré, rien n'est noté. Une mesure qu'on ne peut pas établir rend
`null` — jamais zéro, qui se lirait « mesuré, et parfait ». Les distances sont
en **fraction de la largeur d'image**, la seule unité qui survive à un
changement de résolution (même choix que `travelSlopNorm`, §10).

| Mesure | Unité | Ce qu'elle dit |
|---|---|---|
| `replay.frames_count` | compte | combien d'images ont été mesurées — ce qui dit ce que vaut le reste |
| `click.target_success_ratio` | rapport | clics et clics droits qui avaient une candidate **résolue** sous la main |
| `pointer.error_p50_norm` | rapport | médiane de l'écart du point filtré au point brut |
| `pointer.error_p95_norm` | rapport | 95e centile du même écart |
| `pointer.stationary_jitter_p95_norm` | rapport | le même, **seulement** quand la main est immobile |
| `pinch.false_primary_hz` | Hz | cycles pouce-index appuyé-relâché trop courts pour avoir été voulus |
| `pinch.false_secondary_hz` | Hz | le même, sur le canal pouce-majeur |
| `gesture.false_positive_hz` | Hz | gestes globaux **étouffés** parce qu'une capture était tenue (§4) |
| `interaction.latency_p50_ms` | ms | du contact à son issue |
| `hand.loss_recovery_p95_ms` | ms | de la perte d'une fente à son retour |
| `drag.continuity_ratio` | rapport | part des images de glissement qui en continuaient un |
| `resize.two_hand_stability_ratio` | rapport | part des images de redimensionnement qui avaient encore deux mains |

### Où la trace va

`POST /api/barehands/traces` → `<runtime>/barehands-traces/<horodatage>-<empreinte>.json`,
et **une** ligne dans `runtime/trace.jsonl` par enregistrement
(`barehands.trace_recorded`, code stable dans `data`). Le serveur repasse le
document par la liste blanche : le module JS est de notre côté, le réseau ne
l'est pas — même partage des rôles qu'au § 10. Trois refus codés, rendus dans
`X-Jarvis-Error-Code` : `barehands_trace_schema_unknown`,
`barehands_trace_version_unsupported`, `barehands_trace_invalid`. Un échec
d'envoi est dit à l'écran, journalisé, et la trace **reste lisible dans la
page** (`record.trace()`) : une séance ne se perd pas par une panne de réseau.

### Le banc d'essai

`barehands.input_quality` v1, profil `virtual`, aucune capacité requise, coût
nul. Il rejoue une **trace d'or synthétique**
(`jarvis/testlab/fixtures/barehands/golden.v1.json`) sous la configuration que
ses cinq paramètres décrivent. Elle est synthétique exprès : une trace d'or
versionnée dans un dépôt ne doit être la séance de personne. Elle contient
délibérément un clic **de peu à côté** — trente pixels sous un bouton —, sans
quoi changer l'assistance ne changerait aucun nombre et le banc d'essai
conclurait « ce réglage ne sert à rien » d'une séance incapable de le montrer.

Trois assertions bloquantes : assez d'images mesurées, le tremblement au repos
sous un centième de largeur d'écran, et la majorité des clics sur leur cible.
Node absent rend `MeasurementUnavailable` — une mesure qu'on n'a pas pu prendre
n'est pas une mesure à zéro.

### Ajouter un autre traqueur au même banc

Rien du rejeu ne connaît MediaPipe : il lit une trace. Un traqueur futur
(gant, caméra de profondeur, autre modèle) n'a donc qu'à **produire le même
schéma** — les mêmes scalaires dérivés, par la même couture `deps.onMeasure` —
pour être mesuré par les mêmes douze mesures et comparé au précédent sur une
séance identique. Ce qui changerait, si son vocabulaire différait, est une
version de schéma : `schemaVersion` monte, l'ancien rejeu **refuse** la nouvelle
plutôt que de la deviner, et les deux versions cohabitent sur le disque.

## 15. Mains schématiques (décision 20 de l'affinage d'UI)

Implémentation canonique :
`jarvis/runtime/control_center_barehands_hand_art.js`
(`window.JarvisBarehandsHandArt`), logique pure, sans DOM tant qu'on ne lui
passe pas de document. Couverte par `tests/unit/test_barehands_hand_art_js.py`.

**Un seul vocabulaire de dessin pour toute la fonctionnalité.** La Slice 01
avait tracé une main en trait pour l'icône du contrôle de cycle de vie ; la
carte d'aide en demande cinq de plus et la calibration en demandera autant. Ce
module est l'endroit unique où ces mains existent. Deux jeux auraient dérivé au
premier ajustement, et le symptôme aurait été un utilisateur qui ne reconnaît
pas, dans la calibration, la main apprise dans l'aide.

**Décision 20, littéralement :** trait schématique, presque robotique, et
surtout pas d'anatomie. Moins précis qu'une photo, délibérément. Ce qu'un
dessin doit faire comprendre, c'est *quels doigts bougent et où ils se
touchent*.

### Le vocabulaire

Grille `0 0 24 24`, trait `1.5`, bouts et jointures ronds, `currentColor`.
Point plein (`r = .95`) à l'articulation de chaque doigt. Anneau au trait
(`r = 1.5`) au point de contact d'un pincement fermé. Anneau **en pointillés**
(`r = 3`, motif `2.5 2.5`) pour une région visée — le même motif discontinu que
l'icône d'outil sans moteur de la palette, et pas un troisième langage.

Une posture est **une ligne de table**, pas un SVG dessiné à la main : cinq
doigts, chacun une polyligne de deux à quatre points, plus un point
d'articulation par doigt et d'éventuelles marques. Un seul traceur les
sérialise toutes.

### Les sept postures

| `POSE` | ce qu'elle montre |
| --- | --- |
| `rest` | main ouverte au repos. **Exactement** le tracé servi depuis la Slice 01 : c'est l'icône du bouton et des trois pastilles du sélecteur. |
| `wake_c` | la posture en C (décision 27) : pouce et index, et eux seuls, dessinent un C largement ouvert ; les trois autres doigts sont repliés. |
| `pinch_primary_open` / `pinch_primary_closed` | pincement pouce-index. Le majeur reste **tendu**, hors du geste. |
| `pinch_secondary_open` / `pinch_secondary_closed` | pincement pouce-majeur. L'index est **replié** et le majeur descend : aucun doigt dressé, silhouette franchement différente. |
| `pinch_target` | le pincement visé (décision 28) : le primaire fermé, doigt pour doigt, **plus** un anneau de mire. Jamais un doigt qui pointe. |

### Les invariants, et ce qu'ils achètent

Trois sont épinglés par des tests parce qu'ils sont ce qu'un consommateur peut
supposer sans relire le fichier :

1. **Ouvrir et fermer un pincement ne bouge que les deux doigts qui pincent.**
   Sans lui, une animation ferait sauter la main entière d'une image à l'autre.
2. **Le point de contact est le même pour les deux canaux.** Ce qui distingue
   un pincement de l'autre est le chemin, donc le doigt, donc le sens.
3. **L'ouverture du C se situe entre celle d'un pincement ouvert et celle
   d'une main ouverte**, ce qui est exactement ce que `cPoseScore` mesure : en
   dessous de `wakeGapMin` c'est un pincement en cours, au-dessus de
   `wakeGapMax` c'est une main ouverte (§ 4).

### La surface

`pose(id)` · `poses()` · `handShapes(spec)` · `handSvg(document, spec)` ·
`handMarkup(spec)`, plus les tables `POSE`, `POSE_ORDER`, `DIGIT`,
`DIGIT_ORDER`, `POSES`. `spec` = `{pose, size, mirror, className, title}`.

`handSvg` et `handMarkup` lisent tous deux `handShapes` : **deux sérialiseurs,
un seul dessin**, et un test les compare forme par forme. Un `title` fourni
rend l'image annoncée (`role="img"`) et lui retire `aria-hidden` ; sans lui
elle est décorative, ce qu'est une icône à côté de son libellé. `mirror` pose
la transformation sur un `<g>` interne, jamais sur la racine, qui emporterait
le `<title>`.

**Ce module ne connaît pas les gestes.** Il ne lit pas les contrats, ne nomme
aucun `GESTURE` et ne dit à personne ce qu'une posture déclenche : c'est un
alphabet de formes. Lier une posture à une action appartient à qui affiche. Si
le dessin connaissait les gestes, l'aide aurait un second contrat de gestes,
et c'est ce que le § 16 existe pour empêcher.

**Un refus codé plutôt qu'un défaut plausible :** une posture inconnue lève
`barehands_hand_pose_unknown` et ne retombe **pas** sur `rest`. Un écran qui
montre une main ouverte là où on attendait un pincement enseigne le mauvais
geste, et rien ne le signale.

## 16. Aide et diagnostic rapides (décisions 15 et 16 de l'affinage d'UI)

Implémentation : `control_center_barehands_hud.js` — le même module que le
contrôle de cycle de vie et la palette, pour la même raison qu'à la Slice 03 :
même famille, même feuille, mêmes jetons de ton, et les phrases du sélecteur de
mode y sont déjà écrites une fois. Couverte par
`tests/unit/test_barehands_cards_js.py`.

Une seule carte ouverte à la fois, un seul emplacement (`#barehandsCards`,
rang 82 — au-dessus du menu contextuel qui les ouvre, en dessous de la
confirmation en page). Elles s'installent dans un **troisième** `try` : un
emplacement oublié coûte les cartes, jamais le contrôle de cycle de vie.

### L'aide n'est pas un second contrat de gestes

C'est la contrainte dure, et elle vaut plus que la mise en page. Tout ce qui
peut être lu du contrat l'est :

- les trois états et leurs conséquences sont les phrases du sélecteur de mode
  (`MODE_HINT`, `CAPTION`), pas une seconde rédaction ;
- les durées viennent de `WAKE_HOLD_MS`, `SLEEP_TIMEOUT_MS`,
  `WAKE_INTERVAL_MS`. Le retour en veille est annoncé comme un **défaut**,
  parce qu'il est réglable (§ 9) ;
- les doigts de chaque canal viennent de `PINCH_FINGERS` ;
- les couleurs viennent de `feedbackRole()` **appelée** et de
  `FEEDBACK_TOKENS`, jamais d'une table recopiée ;
- la liste des gestes vient de `GESTURES`.

Ce qui ne peut pas se lire du contrat, c'est la **liaison** geste → action :
elle vit dans le moteur d'interaction. Une seule table la porte
(`GESTURE_BOUND`), et les gestes **non liés sont déduits par soustraction**.
Conséquence voulue : un geste ajouté demain au contrat arrive « sans effet
annoncé » plutôt que promis. Promettre une action que personne n'a branchée est
la faute que cette règle existe pour empêcher.

Aujourd'hui, `GESTURE_BOUND = [c_pose]` — le réveil, par `createWakeDetector` /
`cPoseScore` dans `watch()`. Main ouverte, poing, double fermeture et
claquement sont mesurés et publiés à chaque image et **rien ne les écoute** :
la carte les nomme, sans dessin et sans verbe, dans un bloc qui dit son nom.

Le **pincement secondaire**, lui, est présenté comme une commande au même rang
que le primaire, parce qu'il en est une : il publie `INTERACTION.CONTEXT` (§ 7)
et le pointeur le dépose en un vrai `contextmenu` du DOM.

### Ce que la Slice 04 a supprimé, et pourquoi

Le bloc « Gestes » de l'onglet Expérimental et sa clé `SECTION.gestures` sont
**partis**. Deux de ses phrases étaient devenues fausses :

- il rangeait le pincement pouce-majeur parmi les « reconnus, pas encore
  agissants » — il est lié ;
- il annonçait « pas de glisser-déposer ni de défilement » — `DRAG_START`,
  `DRAG_MOVE`, `DRAG_END` et `SCROLL` sont tous implantés (§ 7), et `SCROLL`
  défile vraiment l'hôte.

Une aide fausse est pire qu'une aide absente : elle se lit comme un contrat.
Rien de l'ancien bloc n'a donc été recopié. La clé n'est pas conservée « au cas
où » non plus : publiée sans que rien ne la dessine, `showSettings` aurait rendu
`{ok:true}` après n'avoir rien montré. `showHelp()` **refuse** sous
`barehands_help_unavailable` quand la carte manque, faute de tout repli.

### Les quatre phrases vraies qui étaient parties avec, et où elles sont

Le bloc supprimé portait deux phrases fausses — c'est ce qui l'a tué — mais
**quatre phrases vraies** sont mortes avec lui. Elles n'avaient pas leur place
dans une carte de gestes, et les y remettre aurait rouvert le mur de texte que
la Slice 04 a eu raison de fermer. Elles ont donc chacune leur place, et le
critère est **la question à laquelle elles répondent** :

| Phrase | Question | Où elle vit |
|---|---|---|
| Le jeton rond suit l'index, grossit au survol, son anneau se remplit au pincement, il se fige pour viser, le clic dépose une onde | « qu'est-ce que je regarde ? » | carte d'aide, bloc **« Ce que vous voyez à l'écran »** (`helpModel().reading`) |
| Le jeton pâle et pointillé est une main que le suivi ne tient pas pour sûre : affichée, cliquable, mais elle ne retarde pas le retour en veille | idem | idem |
| Une liste déroulante ne s'ouvre pas au pincement | « pourquoi ça n'a pas marché ? » | réglages, bloc **« Deux limites connues »** (`limitsHtml()`) |
| L'iframe ai-visualizer ne reçoit pas les clics | idem | idem |

**Pourquoi les deux premières ne sont pas allées aux réglages.** C'est la RÈGLE
ZÉRO qui tranche : un jeton pâle qu'on ne sait pas lire est exactement le cas
où « ça marche » et « c'est cassé » se ressemblent. La réponse doit donc être à
un clic de l'écran où la question se pose — clic droit, Aide — et non dans un
modal de configuration que personne n'ouvre en pleine session.

**Pourquoi les deux dernières ne sont pas allées à l'aide.** Ce sont des
**limites**, pas une légende : elles ne décrivent rien à l'écran, elles disent
ce qui ne marchera pas. La décision 14 range cela du côté des réglages — cet
onglet est de la configuration, et une limite assumée est de la documentation,
pas une action de session. Le bloc **ferme** la section plutôt que de
s'intercaler entre deux contrôles, ne porte ni case ni curseur, et n'entre donc
pas dans le compte des « six réglages ci-dessus » que le bouton de
réinitialisation annonce.

Les deux limites sont **structurelles**, pas des défauts à corriger un jour :
le navigateur réserve l'ouverture d'un `<select>` à un événement de confiance,
et `document.querySelectorAll` ne traverse pas la frontière d'une iframe — le
visage ai-visualizer en est une (`control_center.html:730`). Si l'une des deux
cessait d'être vraie, c'est la phrase qu'il faudrait retirer, pas la limite.

La contrainte du § 16 tient dans les deux nouveaux blocs : les doigts viennent
de `PINCH_FINGERS`, la durée de veille de `SLEEP_TIMEOUT_MS`. Et la pastille
des mains est décrite par **ce qu'elle compte**, jamais par son littéral
« MAINS · 1/2 » — ce libellé vit dans `control_center_barehands.js`, n'est pas
un contrat, et le citer ferait mentir l'aide le jour où il change. Couvert par
`test_the_token_legend_returns_the_true_sentences_slice_04_deleted` et
`test_the_settings_carry_the_two_known_limits`.

### Le diagnostic, et la RÈGLE ZÉRO

Décision 16 : un raccourci vers l'enregistreur existant, pas une seconde
implantation. La carte appelle `record.start()`, `record.stop()` et
`record.state()` — **les mêmes portes** que les deux boutons de l'onglet, qui
restent en place pour le rejeu et la comparaison (§ 14). Rien de ce qui est
retenu ni de ce qui est conservé ne change.

La Slice 02 avait refusé de démarrer une capture depuis un menu qui se
referme : rien à l'écran ne l'aurait datée ni arrêtée. Ce raisonnement tient, et
la carte le **satisfait** au lieu de le contourner. Pendant une capture elle
porte les quatre exigences : un témoin qui bat et une barre qui balaie (ça
tourne), « Enregistrement en cours » (quoi), le temps écoulé **et** le temps
restant relus chaque seconde (depuis combien de temps), un bouton Arrêter, Échap
et l'échéance (comment en sortir). L'échéance et le plafond d'images sont
annoncés **avant** de démarrer, lus de `DEFAULTS` de l'enregistreur et non
écrits ici.

Le battement d'une seconde n'est pas un détail : c'est lui qui voit une séance
arrêtée par son échéance ou par son plafond d'images, que personne n'a
demandée. Sans lui, la carte annoncerait une capture terminée comme si elle
durait.

La phrase de confidentialité est reprise **mot pour mot** de l'onglet : deux
formulations de la même promesse finissent par ne plus promettre la même chose.

## 17. Calibration adaptative et banc d'essai — les contrats (décisions 34 à 71)

Tâche `jarvis-bare-hands-adaptive-calibration-benchmark`, Slice 01. Elle ne
change **aucune conduite** : elle nomme les formes sur lesquelles les Slices 02
à 10 s'appuient. Implémentation canonique : `control_center_barehands_adaptive.js`
(`JarvisBarehandsAdaptive` — l'ancien § 12 du contrat, séparé à la Slice 10
sans changer de conduite : il **étend** `JarvisBarehandsContracts`, mêmes
objets pour les noms du contrat plus les siens, refus au chargement d'un nom
en double ou d'un contrat absent), et § 2 bis de
`control_center_barehands_recorder.js` pour l'échantillon de séance ; couverte
par `tests/unit/test_barehands_adaptive_contracts_js.py`. Les renvois « § 12 du
contrat » plus bas désignent ce module.

**Registre des décisions de la tâche** (toutes dans cette section) :

| # | Décision | Slice | Implémentation / tests principaux |
|---|---|---|---|
| 34 | télémétrie de séance = la trace | 01 | recorder § 2 bis ; `test_barehands_adaptive_contracts_js` |
| 35 | l'épisode de pincement | 01 | `createPinchEpisode` |
| 36 | exemples négatifs | 01 | `createFalseEvent` |
| 37 | retour de l'utilisateur | 01 | `createUserFeedback` |
| 38 | preuve, hypothèse, issue d'essai | 01 | `createEvidence`, `createHypothesis`, `resolveTrialOutcome` |
| 39 | patch d'essai ; pas de lecteur, pas de calibration | 01, 04, 10 | `validateTrialPatch` ; `test_barehands_migration_sweep` |
| 40 | banc d'essai, sans formule | 01 | `createBenchmarkPlan`/`Result` |
| 41 | rétention | 01 | `DATA_RETENTION` |
| 42 | pas de miroir Python (Slice 01) | 01 | — (miroirs ajoutés ensuite, par parité) |
| 43 | segmenteur d'épisodes, latences au vrai détecteur | 02 | `segmentPinchEpisodes` ; `test_barehands_pinch_episodes_js` |
| 44 | seuils dérivés des épisodes | 02 | `deriveEpisodeHysteresis` |
| 45 | la séance porte la preuve | 02 | `cal.session()` |
| 46 | suivre, vouloir pointer, montrer | 03 | `createPointingIntent` ; `test_barehands_pointing_intent_js` |
| 47 | « Bouger sans cliquer » | 03 | étapes `natural_motion`/`aim_no_click` |
| 48 | profil d'essai : trois couches, un chemin | 04 | `composeEffective`, `createTrialManager` ; `test_barehands_trial_profile_js` |
| 49 | présélection bornée par les voisines | 05 | `decideTarget` ; `test_barehands_preselection_js` |
| 50 – 55 | agent de calibration, mode par tour, code chiffre, accord, transport, repli à l'écran | 06 | `calibration_agent.js`, `barehands_calibration.py` ; `test_barehands_calibration_agent*` |
| 56 – 59 | revue d'exercice, passer justifié, horloge et éveil, rapport | 07 (+10) | calibration ; `test_barehands_calibration_review*`, `_residuals_js` |
| 60 – 64 | plan, déroulé, score, avant/après, rangement du banc | 08 | `benchmark.js`, `barehands_benchmark.py` ; `test_barehands_benchmark*` |
| 65 – 68 | Tester : entrée, run, rapport, avant/après | 09 | `benchmark_ui.js` ; `test_barehands_benchmark_ui_js` |
| 69 | enregistrement fusionné | 09 | `mergeProfile`, `_apply_merge` ; `test_barehands_profile_merge` |
| 70 | pincer dans le vide ferme le menu contextuel | 10 | `INTERACTION.EMPTY_PRESS` ; `test_barehands_empty_press_js` |
| 71 | `barehands_test` ; refus de porte qui voyagent | 10 | canal de commandes ; `test_barehands_commands_js`, `_command_channel` |

Les décisions de
cette tâche continuent la numérotation de V1 (1 à 33) ; celles de l'affinage
d'UI, citées « de l'affinage », gardent la leur.

**Une mesure n'est pas une préférence.** La mesure dit ce qui s'est passé ; le
retour de l'utilisateur dit si c'est acceptable ; l'hypothèse relie les deux et
se teste par un essai borné avant que rien ne soit rangé. D'où quatre natures
de forme, qui ne partagent **aucun** champ :

| Nature | Formes | Qui les produit |
|---|---|---|
| fait | échantillon de séance, épisode de pincement, faux événement, résultat de banc | code déterministe (Slices 02, 03, 08) |
| parole | retour utilisateur | la voix ou un bouton (Slices 06, 07) |
| interprétation | preuve, hypothèse, issue d'essai | heuristique ou agent (Slice 06) |
| réglage | patch d'essai | l'agent ou l'UI, **validé** avant application (Slice 04) |

Trois règles propres à ce bloc, au-dessus du refus codé de tout le fichier :

- **Clé inconnue = refus** (`barehands_session_key_unknown`). Ces formes
  traversent des frontières — voix, agent, canal de commandes. Là où
  `normalizeProfile` *ne recopie pas* une clé étrangère (il relit un schéma
  stocké), ces fabriques la *refusent* : elles valident un document venu
  d'ailleurs, et une clé hors schéma est la poche par où un point de main, une
  image ou une phrase libre passerait.
- **Une preuve désigne, elle ne chiffre pas.** Les formes d'interprétation
  citent les faits par **référence de séance** — `se-N` échantillon, `ep-N`
  épisode, `ng-N` faux événement, `fb-N` retour, `ev-N` preuve, `hy-N`
  hypothèse, `tr-N` essai, `ex-N` exercice, `bm-N` résultat de banc. Une
  référence ne veut rien dire hors de sa séance (même idée que `ref` dans une
  trace, § 14) ; elle n'identifie ni une personne ni une machine. Une référence
  de la mauvaise nature (un retour cité comme mesure) se refuse
  (`barehands_session_ref_invalid`), un doublon aussi.
- **Propriétés propres, jamais héritées.** Toute table fermée et toute forme
  comparée se lit par propriété **propre** (`hasOwn` / `ownValue`, et
  `Object.prototype.hasOwnProperty.call` dans l'enregistreur). `clé in table`
  et `table[clé]` trouvaient `constructor`, `toString`, `hasOwnProperty`… hérités
  d'`Object.prototype` : un patch `{toString: 1}` passait pour une clé d'essai
  connue, et un échantillon portant `toString: 'là ça a merdé'` ou
  `constructor: [[.1,.2,.3]]` passait la validation (constat de QA, reprise de
  la Slice 01). Un test présente chacun de ces noms à chaque porte.

**Règle d'extension.** Les Slices 02 à 09 produisent ces formes. Une Slice qui
a besoin d'un mot de plus — un événement, une cause, une clé d'essai, une
métrique — l'ajoute **au vocabulaire existant** du § 12, avec son test et sa
ligne ici ; elle n'ouvre jamais un vocabulaire parallèle chez elle. Étendre est
permis, dupliquer ne l'est pas.

Les fabriques lèvent un `BareHandsSchemaError` comme le reste du contrat ;
`checkSchema(fabrique, brut)` rend le même verdict sous la forme
`{ok, code, errors, value}` pour un appelant qui doit répondre (un reçu, un
outil d'agent). Une erreur de programmation (autre qu'un refus de schéma)
**n'est pas** convertie : elle remonte.

### Décision 34 — la télémétrie de séance réutilise la trace

La séance garde une courte histoire structurée pour qu'une phrase comme « là ça
a merdé » se relie aux événements qui la précèdent. **Pas de seconde liste
blanche** : un échantillon (`readSessionSample`) porte soit une image de trace
lue par `readFrame` — les mêmes `BLANK_HAND`, `BLANK_CANDIDATE`, `BLANK_EVENT`,
`BLANK_GESTURE`, donc la même garantie (§ 14) —, soit un événement de séance
(`BLANK_SESSION_EVENT`) du vocabulaire fermé `SESSION_EVENT` : `pinch_press`,
`pinch_release`, `pinch_cancel`, `click`, `drag_start`, `drag_end`,
`target_preview`, `target_changed`, `capture_start`, `capture_end`,
`wake_start`, `wake_confirmed`, `wake_cancelled`, `pointing_intent_start`,
`pointing_intent_end`, `pointer_shown`, `pointer_hidden`, `lifecycle_change`,
`ui_effect`, `false_event`, `feedback`, `trial_applied`, `trial_rolled_back`,
`trial_accepted`. L'enveloppe : `schemaVersion`, `ref` (`se-N`), `t` (ms depuis
le début de la séance, jamais l'heure murale), `stage`, `exerciseRef`,
`trialRef`, et exactement un de `frame` / `event`.

Un événement porte au plus : `channel`, `slot`, `falseKind`, `region`,
`distancePx`, `latencyMs`, `score` (0..1, intention de réveil ou de pointage) et
`ref` — ce qu'il **désigne** (`fb-3` pour un retour : le marqueur, jamais le
texte). `ui_effect` date l'instant où l'écran a **montré** l'effet : la latence
ressentie se lit entre le geste et lui.

**Le validateur strict** (`validateSessionSample`) tient en une phrase : un
échantillon est valide **s'il est un point fixe de la liste blanche** — aucune
clé en plus (`barehands_session_key_unknown`), aucune en moins
(`barehands_session_key_missing`), et la lecture le rend inchangé
(`barehands_session_not_derived` sinon). Un tableau de points, une image en
base64, un objet libre ou une phrase ne sont jamais des points fixes, puisque
la lecture ne les recopie pas : le refus ne dépend d'aucune liste d'interdits
qu'on aurait pu oublier de compléter. Les clés se comparent par propriété
**propre**, des deux côtés : un nom hérité (`toString`, `constructor`…) n'est
jamais une clé connue. La garde de forme au chargement de l'enregistreur
(`assertDerivedOnly`) balaie aussi ces deux nouvelles formes.

`pointing_intent_start`/`_end` et `pointer_shown`/`_hidden` existent parce que
suivre une main, vouloir pointer et montrer un curseur sont **trois** états
(décision 3, Slice 03) : c'est l'écart entre l'intention et le curseur qui se
mesure.

**Plafonds.** Une image de séance porte au plus `SESSION_LIST_MAX` (32)
candidates, issues et gestes : la lecture tronque, la validation refuse
(`barehands_session_list_too_long`). L'historique de séance
(`createSessionHistory`) valide chaque échantillon à l'entrée, en garde au plus
`SESSION_HISTORY_MAX` (3 000), oublie le plus ancien au-delà et **compte** ce
qu'il a oublié (`dropped()`).

### Décision 35 — l'épisode de pincement

`createPinchEpisode`. Un pincement intentionnel découpé en phases
(`EPISODE_PHASE_SEQUENCE` : `open_baseline → closing → minimum → opening →
open_baseline`) remplace le quantile sur toutes les images, qui défavorise le
pincement vif.

| Champ | Sens | Contrainte |
|---|---|---|
| `ref`, `channel`, `slot`, `handedness`, `stage` | identité dans la séance | `ep-N` ; canal `primary`/`secondary` |
| `exerciseRef`, `trialRef` | l'exercice joué, l'essai en cours | `ex-N`, `tr-N` ou `null` ; c'est `trialRef` qui range un épisode « avant » ou « après » un patch |
| `startT`, `endT`, `durationMs` | début de la fermeture → retour à la ligne de base | `durationMs = endT − startT`, fourni faux = refus |
| `closingMs`, `minimumMs`, `openingMs` | durée de chaque phase | somme ≤ `durationMs` |
| `baselineBefore`, `baselineAfter`, `minRatio` | rapports pouce-doigt / paume | `minRatio` ≤ les deux lignes de base |
| `closingVelocity`, `openingVelocity` | paume/s | ≥ 0 |
| `pressLatencyMs` | appui du détecteur − **début du minimum** | −2000 … 5000 ; `null` = jamais tranché |
| `releaseLatencyMs` | relâchement du détecteur − **début de la réouverture** | idem ; `null` = relâchement collé |
| `travelPx`, `stillness`, `quality` | déplacement, immobilité et qualité pendant l'épisode | ≥ 0 ; 0..1 ; 0..1 |
| `complete` | l'épisode est revenu à sa ligne de base ouverte (les cinq phases ont été vues) | booléen exigé ; le segmenteur actuel n'émet que `true` (voir ci-dessous) |

Un épisode dont une phase manque n'est **pas** émis : le segmenteur de la
Slice 02 le refuse sous un code de `EPISODE_REJECT` (décision 43). Le champ
`complete` n'est donc pas un second verdict sur les mêmes épisodes : dans une
séance de calibration il vaut toujours `true` (réconcilié à la Slice 10). Il
reste **exigé** pour qu'un futur producteur qui garderait un épisode tronqué
(coupé par une échéance, par exemple) doive le dire ; les agrégations
(`deriveEpisodeHysteresis`) ne retiennent que les épisodes
`complete === true`.

**Les latences se mesurent depuis un repère physique, pas depuis un seuil**, et
elles peuvent être négatives : un détecteur qui tranche pendant la fermeture
rend une latence négative. Un repère pris sur le seuil changerait avec le seuil
qu'on teste — et comparer deux seuils est précisément à quoi elles servent. Une
incohérence (fin avant début, phases plus longues que l'épisode, minimum
au-dessus d'une ligne de base) est une segmentation ratée :
`barehands_episode_inconsistent`, jamais une mesure exigeante.

### Décision 36 — les exemples négatifs

`createFalseEvent`, le schéma — produit depuis la Slice 03 par l'exercice
« Bouger sans cliquer » (décision 47). Pendant un
exercice de mouvement naturel ou de visée sans clic, tout appui, tout réveil,
toute acquisition de cible est faux par construction. `FALSE_EVENT` :
`false_press`, `false_secondary_press`, `unintended_wake`,
`unintended_target`, `unintended_pointer` (un curseur montré sans intention de
pointer : ce qui rend la cause `pointer_shown_without_intent` mesurable, avec
la métrique `unintended_pointer_rate`). Champs : `ref` (`ng-N`), `falseKind`, `t`, `slot`,
`stage`, `exerciseRef`, et `sampleRef` — l'échantillon de séance qui le
montre : la preuve reste dans la télémétrie.

### Décision 37 — le retour de l'utilisateur

`createUserFeedback`. Une taxonomie **fermée** de ce que l'utilisateur veut
dire, **plus le texte tel qu'il l'a dit**. Les catégories sont une
interprétation (de l'agent, ou du bouton pressé) ; le texte est le fait.
Garder les deux permet de réinterpréter sans redemander. Un retour n'est
**jamais** un réglage (`pressRatio` dans un retour : clé refusée) ; il
contraint l'interprétation des mesures.

| Catégorie | Ce qui a été dit | Causes à regarder (`FEEDBACK_CAUSES`) |
|---|---|---|
| `fine` | « là c'est nickel » | — |
| `press_missed` | « le clic ne passe pas » | `press_threshold_too_strict`, `tracking_quality` |
| `false_click` | « ça clique tout seul » | `press_threshold_too_loose`, `tracking_quality` |
| `release_sticky` | « le release colle » | `release_threshold_too_far`, `release_confirmation_too_slow` |
| `release_early` | « ça lâche tout seul » | `release_confirmation_too_fast`, `tracking_quality` |
| `drag_starts_too_early` | « le drag part trop vite » | `click_drag_separation_too_tight`, `stillness_misjudged` |
| `drag_hard_to_start` | « je n'arrive pas à déplacer » | `click_drag_separation_too_loose` |
| `hard_to_aim` | « j'arrive pas à viser » | `target_assist_too_weak`, `pointer_filter_too_noisy`, `pointer_filter_too_smooth`, `user_learning` |
| `wrong_target` | « il prend l'étoile d'à côté » | `target_assist_too_strong`, `zone_hysteresis_too_narrow` |
| `jumpy_pointer` | « ça saute » | `pointer_filter_too_noisy`, `tracking_quality` |
| `laggy` | « ça lag » | `pointer_filter_too_smooth`, `release_confirmation_too_slow` |
| `pointer_unwanted` | « le curseur apparaît quand je bouge juste la main » | `pointer_shown_without_intent`, `wake_too_sensitive` |
| `wake_hard` | « il ne se réveille pas » | `wake_too_strict`, `tracking_quality` |
| `unclear` | dit, mais pas classable — le texte reste | — |

Pourquoi ces quatorze : chacune sépare une **famille de paramètres** différente
(appui, relâchement, clic/glissement, filtre, cible, réveil) ou un sens
différent sur la même famille (collé / trop tôt, trop tôt / trop dur). Deux
plaintes que le même réglage corrige dans le même sens n'ont pas deux noms. La
table des causes est un **point de départ** pour l'agent, jamais une
conclusion.

Champs : `ref` (`fb-N`), `categories` (au moins une, dédoublonnées, trois
distinctes au plus — `barehands_feedback_too_many_categories` ; `fine` et
`unclear` ne se combinent avec rien — `barehands_feedback_contradictory`), `text` (≤ 500
caractères, rogné ; `barehands_feedback_text_too_long` au-delà), `source`
(`voice` | `ui`), `t`, `stage`, `exerciseRef`. Un retour **vocal** garde
toujours son texte : sans lui, la catégorie serait invérifiable. Un retour
d'UI peut n'être qu'un bouton.

### Décision 38 — preuve, hypothèse, issue d'essai

**Les métriques** (`CALIBRATION_METRIC`) sont le vocabulaire commun des faits :
une preuve, un delta d'essai et un résultat de banc parlent des mêmes choses
avec les mêmes mots. Chacune a une unité (`METRIC_UNIT`) et un sens préféré
`better` (`lower`, `higher` ou `null`) — un **fait de la métrique**, pas une
formule de score. Chacune a aussi des **bornes de valeur** (`min`, `max`) : une
latence de détection peut être négative (décision 35), un rapport tient dans
0..1, un compte est entier, et un compte « par essai » (`perTrial`) ne dépasse
pas le nombre d'essais. Résumés (`METRIC_AGGREGATE`) : `p50`, `p95` (quantile
**linéaire**, `quantile`, le même que le rejeu du § 14, qui le lit d'ici),
`mean`, `max`, `count`. `rate` en est sorti : un taux est une métrique
(`false_press_rate`), pas une façon d'en résumer une autre.

**Métriques du rejeu, métriques de séance.** Deux tables pour deux questions :
`METRIC_KEYS` de l'enregistreur rejoue une trace hors ligne, en fractions d'image
et en hertz, sous des noms figés par le miroir Python et les rapports écrits ;
`CALIBRATION_METRIC` mesure une séance ou un banc en direct, en pixels de
fenêtre et par minute. Là où elles disent la même chose, la correspondance est
écrite (`REPLAY_METRIC_EQUIVALENTS`) et testée contre la table du rejeu :

| Métrique de séance | Clé du rejeu | Conversion |
|---|---|---|
| `false_press_rate` | `pinch.false_primary_hz` | × 60 (hz → par minute) |
| `false_secondary_press_rate` | `pinch.false_secondary_hz` | × 60 |
| `pointer_jitter_px` | `pointer.stationary_jitter_p95_norm` | × largeur de la fenêtre, résumé p95 |

Les autres clés du rejeu n'ont pas d'équivalent ici : `interaction.latency_p50_ms`
mesure le délai d'une issue d'interaction, pas une latence de détection de
pincement.

**Preuve** (`createEvidence`) : `ref` (`ev-N`), `metric` + `aggregate`,
`sourceRefs` (mesures : `se`, `ep`, `ng`, `bm`) et `feedbackRefs`. Elle
**désigne** ; sa valeur se recalcule depuis les références par du code
déterministe. Une clé `value`, `values`, `number`, `measure` ou `result` se
refuse avec un code à elle, `barehands_evidence_value_embedded` : c'est la
tentation exacte, et une valeur recopiée par un agent est indiscernable d'une
valeur inventée. Une preuve chiffrée cite au moins une mesure ; une preuve
sans rien de cité ne prouve rien (`barehands_evidence_unsourced`).

**Hypothèse** (`createHypothesis`) : `ref` (`hy-N`), `cause`
(`HYPOTHESIS_CAUSE_KEYS`), `confidence` ∈ [0, 1], `status` (`open`,
`supported`, `weakened`, `rejected`), `evidenceRefs`, `feedbackRefs`,
`trialRefs`. Aucune hypothèse ne naît de rien (une preuve ou un retour cité) ;
`supported` exige une preuve **mesurée** ; `weakened`/`rejected` exigent l'essai
ou la preuve qui l'a démentie. C'est ce qui empêche de revenir au même
diagnostic après qu'un essai l'a contredit : le démenti est **cité**.

Chaque cause nomme les clés d'essai qui la testeraient :

| Cause | Clés d'essai |
|---|---|
| `press_threshold_too_strict`, `press_threshold_too_loose` | `pressRatio`, `secondaryPressRatio`, `pressFrames` |
| `release_threshold_too_far` | `releaseRatio`, `secondaryReleaseRatio`, `releaseDeltaRatio` |
| `release_confirmation_too_slow` | `releaseFrames`, `releaseMs` |
| `release_confirmation_too_fast` | `releaseFrames`, `releaseMs`, `releaseDoubtMaxMs` |
| `click_drag_separation_too_tight` | `clickSlopPx`, `dragSlopPx`, `clickMaxMs`, `clickStillnessMin` |
| `click_drag_separation_too_loose` | `clickSlopPx`, `dragSlopPx` |
| `pointer_filter_too_smooth`, `pointer_filter_too_noisy` | `minCutoffHz`, `betaCutoff` |
| `stillness_misjudged` | `stillSpeedPx`, `moveSpeedPx`, `clickStillnessMin` |
| `target_assist_too_weak`, `target_assist_too_strong` | `assistance` |
| `zone_hysteresis_too_narrow` | `targetZonePx`, `targetZoneHoldPx` |
| `wake_too_sensitive` | `wakeHoldMs`, `wakeScore`, `wakeGapMin` |
| `wake_too_strict` | `wakeHoldMs`, `wakeScore`, `wakeGapMin`, `releaseRatio` (sous 0,43, le plancher du C n'abaisse qu'avec le relâchement : `releaseRatio < wakeGapMin`), `pointingFoldStartPalms`, `pointingFoldEndPalms` (doigts « trop dépliés » : la rampe du repli, 28/09) |
| `pointer_shown_without_intent` | — mesurable dès maintenant (`unintended_pointer`, `unintended_pointer_rate`) ; la Slice 03 ajoute ses clés d'essai selon la règle d'extension |
| `tracking_quality` | — (éclairage, caméra : aucun réglage de cette table) |
| `user_learning` | — (l'utilisateur apprend : pas un paramètre) |

Une cause sans clé est légitime : elle dit qu'aucun réglage ne la corrige, ce
qui est une réponse. Une cause qui citerait une clé non branchée se refuse au
chargement du module.

**Issue d'essai : l'agent cite, le code chiffre.** L'issue qu'un agent (ou
l'UI) écrit — `createTrialOutcome` — ne porte **aucun nombre** : `trialRef`
(`tr-N`), `verdict` (`improved`, `no_change`, `worse`, `inconclusive`),
`comparisons` (`[{metric, aggregate}]`), `beforeRefs`, `afterRefs`,
`hypothesisRefs`, `feedbackRefs`. `before`, `after`, `delta` ou `deltas`, où
qu'ils soient, se refusent (`barehands_evidence_value_embedded`) : la première
version de cette Slice laissait l'agent écrire ses deux nombres, et la QA a
montré qu'il pouvait alors inventer n'importe quel « mieux ». Une même mesure
citée avant **et** après se refuse (`barehands_trial_refs_overlap`) : elle rend
un delta nul par construction. `improved` et `worse` exigent une comparaison ou
un retour cité ; `no_change` et `inconclusive` peuvent être muets.

Les nombres viennent d'un **jeu de mesures** (`createMeasurementSet` :
référence → `{métrique: valeur | null}`, valeurs dans les bornes de leur
métrique) que produisent les moteurs des Slices 02 à 05 et que possède la
Slice 04/06 — jamais un agent. `computeTrialDeltas(issue, mesures)` résume
chaque comparaison des deux côtés (`aggregateMetric`) et rend
`{metric, aggregate, before, after, delta, direction}`, `direction` lu sur
`better` (`better`, `worse`, `same`, ou `null` sans sens préféré ou sans
mesure ; `count` n'a pas de sens). Une référence absente du jeu se refuse
(`barehands_measurement_missing`).

**Seule une issue résolue compte.** `createTrialOutcome` ne vérifie qu'une
**forme** ; une issue ne peut être rangée, ni peser sur la confiance d'une
hypothèse, qu'après que `resolveTrialOutcome(issue, mesures, contexte)` a
réussi — c'est la seule qu'on ait le droit de ranger. Le contexte
`{appliedAt, feedback, hypotheses}` porte l'instant (ms de séance) où l'essai
a été appliqué et les **enregistrements** des retours et des hypothèses cités ;
une référence ne compte qu'une fois retrouvée :

- retour cité introuvable : `barehands_trial_feedback_missing` ; hypothèse
  citée introuvable : `barehands_trial_hypothesis_missing` ; retour cité sans
  `appliedAt` : `barehands_trial_applied_at_missing` ; retour antérieur (ou
  simultané) à l'essai — il parle de l'ancien réglage :
  `barehands_trial_feedback_stale` ;
- **plaintes visées** : celles dont `FEEDBACK_CAUSES` contient la cause d'une
  hypothèse citée (l'inverse de la table ; `release_threshold_too_far` est
  visée par `release_sticky`) — sans hypothèse citée, toutes les plaintes
  (toutes les catégories sauf `fine` et `unclear`) ;
- un retour **soutient** `improved` s'il vaut `fine` ou ne contient aucune
  plainte visée (le symptôme qui a ouvert l'hypothèse a disparu ; `unclear`
  seul ne soutient rien), et `worse` s'il contient une plainte visée ; un
  retour cité qui dit le contraire du verdict se refuse
  (`barehands_trial_feedback_contradicts`) ;
- seuls les deltas qui ont un sens (`better`/`worse`) comptent : un côté non
  mesuré ou un `count` n'en a pas.

`improved` exige alors un delta `better` ou un retour qui le soutient, et
aucun `worse` sans `better` — démenti par un chiffre :
`barehands_trial_verdict_contradicted` ; soutenu par rien :
`barehands_trial_verdict_unsupported`. `worse` symétriquement. Le bruit ne
dément pas `no_change`, et `inconclusive` n'a rien à prouver.

### Décision 39 — le patch d'essai, et pas de lecteur, pas de calibration

`TRIAL_KEYS` est la **liste fermée** de ce qu'un essai peut toucher.
`validateTrialPatch(patch, base)` rend `{ok, code, errors, value}` et liste
**toutes** les fautes d'un coup. `base` = les valeurs effectives actuelles (la
Slice 04 les fournit) ; une clé absente vaut son défaut, et les invariants se
jugent sur `défauts ← base ← patch` — un patch valide seul peut inverser une
paire avec la valeur qu'il ne touche pas. Huit clés au plus par essai
(`barehands_trial_patch_too_wide`) : au-delà, l'issue ne dit plus laquelle a
compté.

| Clé | Famille | Unité | Bornes d'essai | Défaut | Lecteur (moteur) | Rangement |
|---|---|---|---|---|---|---|
| `pressRatio` | press | palm_ratio | 0,1 – 0,4 | 0,28 | `createContactState` (par main : `createPinchIntentEngine.handOverrides`) | profil `pressRatio` |
| `releaseRatio` | release | palm_ratio | 0,2 – 0,8 | 0,42 | idem | profil `releaseRatio` |
| `secondaryPressRatio` | press | palm_ratio | 0,1 – 0,4 | 0,28 | idem, canal secondaire | profil |
| `secondaryReleaseRatio` | release | palm_ratio | 0,2 – 0,8 | 0,42 | idem, canal secondaire | profil |
| `pressFrames` | press | frames (entier) | 1 – 4 | 2 | `createContactState` | profil `tuning` (décision 48) |
| `releaseFrames` | release | frames (entier) | 1 – 5 | 2 | `createContactState` | profil `tuning` (décision 48) |
| `releaseMs` | release | ms | 0 – 250 | 60 | `createContactState` | profil `tuning` (décision 48) |
| `releaseDeltaRatio` | release | palm_ratio | 0,05 – 0,35 | 0,15 | `createContactState` | profil `tuning` (décision 48) |
| `releaseDoubtMaxMs` | release | ms | 100 – 800 | 400 | `createContactState` | profil `tuning` (décision 48) |
| `clickSlopPx` | click_drag | px | 3 – 48 | 12 | `createPinchChannel` | profil `tuning` (décision 48) |
| `dragSlopPx` | click_drag | px | 6 – 104 | 26 | `createPinchChannel` | profil `tuning` (décision 48) |
| `clickMaxMs` | click_drag | ms | 150 – 900 | 400 | `createPinchChannel` | profil `tuning` (décision 48) |
| `clickStillnessMin` | click_drag | unit | 0,2 – 0,9 | 0,5 | `createPinchChannel` | profil `tuning` (décision 48) |
| `minCutoffHz` | pointer_filter | hz | 0,3 – 4 | 1,2 | `createPointerFilter` | profil `tuning` (décision 48) |
| `betaCutoff` | pointer_filter | hz_per_px_per_s | 0 – 0,05 | 0,012 | `createPointerFilter` | profil `tuning` (décision 48) |
| `stillSpeedPx` | stillness | px_per_s | 8 – 80 | 28 | `createStillness` | profil `tuning` (décision 48) |
| `moveSpeedPx` | stillness | px_per_s | 200 – 900 | 420 | `createStillness` | profil `tuning` (décision 48) |
| `assistance` | target | unit | 0 – 1 | 0,5 | `createTargetResolver.reach` (× `targetAssistPx`) | réglage `assistance` |
| `targetZonePx` | target | px | 6 – 30 | 14 | `bandFor` ← `createTargetResolver` | profil `tuning` (décision 48) |
| `targetZoneHoldPx` | target | px | 8 – 40 | 20 | `bandFor` ← `createTargetResolver` | profil `tuning` (décision 48) |
| `targetSwitchPx` | target | px | 0 – 12 | 8 | `decideTarget` ← `createTargetResolver` (décision 49) | profil `tuning` (décision 48) |
| `targetAmbiguityMax` | target | unit | 0,5 – 1 | 0,8 | `decideTarget` ← `createTargetResolver` (décision 49) | profil `tuning` (décision 48) |
| `targetHoldRatio` | target | unit | 0,3 – 0,8 | 0,5 | `decideTarget` ← `createTargetResolver` (décision 49 ; invariant `targetHoldRatio ≤ targetAmbiguityMax`) | profil `tuning` (décision 48) |
| `wakeHoldMs` | wake | ms | 400 – 2000 | 1000 | `createWakeDetector` | profil `tuning` (décision 48) |
| `wakeScore` | wake | unit | 0,3 – 0,8 | 0,5 | `createWakeDetector` | profil `tuning` (décision 48) |
| `wakeGapMin` | wake | palm_ratio | 0,3 – 0,7 | 0,46 | `cPoseScore`, `wakePostureScore` ← options vivantes du contrôleur ; étape du C (bande effective, `wakeOptions()`) — 28/09/2026 | profil `tuning` |
| `pointingEnterScore` | pointing | unit | 0,3 – 0,9 | 0,5 | `createPointingIntent` (décision 46) | profil `tuning` (décision 48) |
| `pointingExitScore` | pointing | unit | 0,1 – 0,6 | 0,3 | `createPointingIntent` | profil `tuning` (décision 48) |
| `pointingEnterMs` | pointing | ms | 0 – 600 | 150 | `createPointingIntent` | profil `tuning` (décision 48) |
| `pointingExitMs` | pointing | ms | 200 – 1000 | 300 | `createPointingIntent` (plancher = cadence du guetteur de veille, 200 ms : plus court, chaque écart entre deux mesures de veille serait une perte) | profil `tuning` (décision 48) |
| `pointingMotionFloor` | pointing | unit | 0 – 1 | 0,4 | `createPointingIntent` | profil `tuning` (décision 48) |
| `pointingFoldStartPalms` | pointing | palm_ratio | 1,3 – 1,55 | 1,45 | `pointingPostureScore`, `wakePostureScore` ← `createController` (décision 46) | profil `tuning` (décision 48) |
| `pointingFoldEndPalms` | pointing | palm_ratio | 1,5 – 1,8 | 1,6 | idem | profil `tuning` (décision 48) |
| `jitterPx` | tracking | px | 0 – 200 | — | **aucun** (`reader: null`) | profil `jitterPx` |

**Pas de lecteur, pas de calibration** (READINESS D4). `reader: null` dit
qu'aucune fonction du moteur ne lit la valeur : `jitterPx` est nommé pour qu'on
sache qu'il existe dans le profil, mais il n'est pas dans
`TRIAL_ADVERTISED_KEYS` et `validateTrialPatch` le **refuse**
(`barehands_trial_key_not_wired`). `reachNorm` n'est pas dans la table du tout
(une forme `{x,y,w,h}`, pas un scalaire) et n'a pas davantage de lecteur. Les
brancher — ou les retirer de `PROFILE_CALIBRATING_KEYS`, avec migration — était la
Slice 04 : ils en sont **retirés** (décision 48, § 10). Un test vérifie que chaque lecteur nommé est une fonction qui existe
dans `control_center_barehands.js`.

Ce que `reader` **ne dit pas** : qu'un essai sait déjà porter la valeur à chaud.
Ce chemin (`JarvisBarehands.trial.*`) est la décision 48. Les valeurs d'essai
sont des valeurs **effectives** du moteur (`clickSlopPx` après composition, par
exemple) ; leur composition avec `sensitivity` et `travelSlopNorm` (le rapport
`26/12` n'est plus qu'un défaut dérivé) est aussi la décision 48. Même
raison pour `assistance` plutôt que `targetAssistPx` : le rayon vaut
`targetAssistPx × assistance × 2`, et deux boutons pour un même rayon se
contrediraient au premier essai. `sensitivity` n'est pas une clé d'essai : il
divise deux tolérances que l'essai règle directement.

**Défauts** : recopie de `JarvisBarehandsCore.DEFAULTS` (le bloc pur se charge
seul sous node), tenue par un test de parité, comme `qualityFloor`.
**Bornes** : chaque défaut tient dans ses bornes (refus au chargement) ; les
bornes d'une clé rangée tiennent dans celles du rangement (`HAND_BOUNDS` côté
serveur, `SETTINGS_BOUNDS` côté page) ; et le moteur se construit aux deux
extrémités (tous les minima ensemble, tous les maxima ensemble).

**Invariants** (`TRIAL_INVARIANTS`) — rien d'inventé, chacun a déjà son refus :
`pressRatio < releaseRatio` et `secondaryPressRatio < secondaryReleaseRatio`
(`assertHysteresis` du profil, `options()` du moteur), `clickSlopPx ≤
dragSlopPx`, `stillSpeedPx < moveSpeedPx`, `targetZonePx ≤ targetZoneHoldPx`,
`pointingExitScore ≤ pointingEnterScore` et `pointingFoldStartPalms <
pointingFoldEndPalms` (strict) (Slice 03, décision 46)
(invariants de paire d'`options()` ; les égalités y sont permises, elles le
restent ici, et un test épingle `≤` plutôt que `<`). Plus
`releaseRatio < wakeGapMin` (strict) : un pincement en cours ne doit jamais se
lire comme une posture de réveil (`cPoseScore`). `wakeGapMin` était une
**ancre** (`TRIAL_ANCHORS`, 0,46) ; depuis le 28/09/2026 c'est une clé d'essai
(retour : un C serré voulu par l'utilisateur refusé « trop proches », et
« faut que ce soit une valeur de paramètre modifiable »), et la paire se juge
contre sa valeur **effective**. `TRIAL_ANCHORS` reste, vide. Au rangement,
c'est une ancre et non une paire (`PROFILE_TUNING_ANCHORS` =
`{releaseRatio: 'wakeGapMin'}`) : jugée seulement quand le relâchement est
rangé, contre le `wakeGapMin` rangé ou son défaut — un `wakeGapMin` rangé seul
vaut, puisque l'essai l'a jugé main par main et qu'une main mesurée garde sa
paire hors de `tuning`.
`sleepTimeoutMs > wakeHoldMs` n'a pas de ligne : le plancher du
réglage (5 000 ms) est au-dessus du plafond d'essai (2 000 ms). Une violation :
`barehands_trial_invariant_violated`, portée par la clé du patch.

### Décision 40 — le banc d'essai, sans formule

Le schéma seulement ; **aucune formule de score** (Slice 08, qui doit la
justifier). Rien ici n'a de champ qui porte un réglage : le banc ne change
jamais le profil.

- **Exercices** (`BENCHMARK_EXERCISE`) : `target_acquisition`,
  `no_click_tracking`, `nearby_targets`, `drag_drop`, `moving_target`,
  `chained`.
- **Plan** (`createBenchmarkPlan`) : `seed` (entier non signé 32 bits) et
  `exercises` `[{ref: ex-N, kind, trials}]` (1 à 24 exercices, 1 à 50 essais).
  Deux graines donnent deux dispositions **équivalentes mais pas identiques** ;
  la même graine rejoue la même.
- **Résultat** (`createBenchmarkResult`) : `ref` (`bm-N`), `seed`, `runAt`
  (ms depuis l'époque, fourni par l'appelant — c'est l'ordre avant/après),
  l'**identité du profil** mesuré — `profileSource` (`defaults`, `saved`,
  `trial`), `trialRef` (exigé pour `trial`, et seulement pour lui),
  `profileFingerprint` (8 à 64 caractères hexadécimaux, facultatif, calculé par
  l'appelant sur les valeurs effectives) — et, par exercice, **toutes**
  les métriques brutes de son type (`BENCHMARK_EXERCISE_METRICS`), `null` si
  non mesurée — deux résultats ont donc toujours la même forme. Chaque valeur
  tient dans les bornes de sa métrique : une latence de banc a la **même
  définition** que celle d'un épisode (décision 35), donc elle peut être
  négative ; un compte est entier ; un compte par essai ne dépasse pas
  `trials`. Rien d'agrégé :
  les dimensions et le score se calculent dessus ; les stocker serait une
  seconde vérité. `benchmarkComparable(a, b)` : même suite d'exercices (types et
  nombre d'essais), graines libres — des graines différentes sont justement ce
  qui sépare l'effet du réglage de l'apprentissage de la disposition.
  Depuis la Slice 08, plan et résultat portent aussi `planClass` (facultatif,
  absent = classe courante) ; le résultat porte `viewport` (`width`,
  `height`, `scale`) et, par exercice, `samples` (au plus
  `BENCHMARK_SAMPLES_MAX` = 64 nombres par métrique, bornés comme elle) ;
  `benchmarkComparable` exige même classe, même classe de fenêtre grossière
  (`benchmarkViewportClass`) et même suite (décisions 60 et 63). `runAt` est
  borné à `Number.MAX_SAFE_INTEGER`. La métrique `timeout_count` (compte par
  essai, dimension `acquisition`) et `release_latency_ms` sur les exercices de
  sélection ont été ajoutés par la règle d'extension (décision 61).

| Exercice | Métriques brutes |
|---|---|
| `target_acquisition` | `acquisition_ms`, `missed_click_count`, `wrong_target_count`, `reacquisition_count`, `press_latency_ms`, `timeout_count`, `release_latency_ms` |
| `no_click_tracking` | `false_click_count`, `false_press_rate`, `false_secondary_press_rate`, `unintended_target_rate`, `unintended_pointer_rate`, `pointer_jitter_px` |
| `nearby_targets` | `acquisition_ms`, `wrong_target_count`, `target_ambiguity`, `reacquisition_count`, `timeout_count`, `release_latency_ms` |
| `drag_drop` | `drag_success_rate`, `premature_drop_count`, `placement_error_px`, `release_latency_ms` |
| `moving_target` | `acquisition_ms`, `pointer_lag_ms`, `missed_click_count`, `reacquisition_count`, `timeout_count` |
| `chained` | `transition_ms`, `missed_click_count`, `wrong_target_count`, `premature_drop_count`, `release_latency_ms`, `timeout_count` |

Les **dimensions** décrivent la qualité d'interaction **du système** pour ce
profil — jamais « la précision de l'utilisateur » :

| Dimension | Métriques brutes |
|---|---|
| `acquisition` | `acquisition_ms`, `reacquisition_count`, `timeout_count` |
| `selection_accuracy` | `wrong_target_count`, `missed_click_count`, `target_ambiguity` |
| `false_positive_resistance` | `false_click_count`, `false_press_rate`, `false_secondary_press_rate`, `unintended_target_rate`, `unintended_pointer_rate` |
| `release_reliability` | `release_latency_ms`, `premature_drop_count` |
| `drag_drop` | `drag_success_rate`, `placement_error_px` |
| `pointer_stability` | `pointer_jitter_px` |
| `reactivity` | `pointer_lag_ms`, `press_latency_ms` |
| `transitions` | `transition_ms` |

Refusé au chargement : une dimension qui cite une métrique qu'aucun exercice ne
mesure, et une métrique mesurée qui ne nourrit aucune dimension.

### Décision 41 — ce qui reste, ce qui s'efface

`DATA_RETENTION`. `session` : en mémoire de la page pendant la séance, effacé à
sa fin, jamais posté. `persistent` : rangé côté serveur. `opt_in` : seulement si
l'utilisateur a lancé l'enregistreur (§ 14).

| Donnée | Rétention | Où, et pourquoi |
|---|---|---|
| `session_sample` | session | page ; elle ne part **pas** sur `/api/barehands/traces` |
| `pinch_episode` | session | page ; seules ses conséquences acceptées restent |
| `false_event` | session | page |
| `user_feedback` | session | page ; le texte dit est une parole, pas une mesure — il ne survit pas à la séance |
| `evidence` | session | page |
| `hypothesis` | session | page |
| `trial_patch` | session | page ; un essai non accepté ne laisse rien |
| `trial_outcome` | session | page |
| `accepted_trial_values` | persistent | profil (`barehands_calibration_profile`) ou réglages v2, selon `store` — **la seule écriture** de la séance, sur `accept` (Slice 04) |
| `benchmark_plan` | session | page ; la graine suffit à le rejouer |
| `benchmark_result` | persistent | un résumé par run pour l'avant/après : métriques brutes **et leurs échantillons scalaires** (64 nombres au plus par métrique — une valeur par essai, par épisode ou par point visé, jamais une image ni une trace), fenêtre, graine, profil ; `<runtime_root>/barehands-benchmarks.json`, 20 au plus, effaçable (décision 64) |
| `diagnostic_trace` | opt_in | `<runtime_root>/barehands-traces/`, § 14 |

Aucune image, aucune vidéo, aucun point de main n'entre dans aucune ligne
(décision 32, inchangée).

### Décision 42 — pas de miroir Python à cette Slice

Python ne lit aucune de ces formes aujourd'hui : la télémétrie de séance reste
dans la page, et rien de nouveau n'est posté. Un miroir écrit maintenant serait
une seconde vérité sans lecteur. Ce qui est tenu **dès maintenant** l'est par
parité, sans code Python nouveau : les bornes d'essai des clés rangées dans le
profil tiennent dans `barehands_profile.HAND_BOUNDS`. Le miroir viendra avec
son premier lecteur : la Slice 04 pour les valeurs acceptées — fait,
`barehands_profile.TUNING_BOUNDS` / `TUNING_PAIRS`, tenus par parité avec
`PROFILE_TUNING_BOUNDS` (décision 48) —, et les résumés de banc — fait par la Slice 08,
`barehands_benchmark.py`, patron `barehands_trace` (liste blanche serveur, test de parité), décision 64.

### Décision 43 — le segmenteur d'épisodes, et des latences prises au vrai détecteur

Slice 02 (adaptative). Implémentation : § 3 bis de
`control_center_barehands_calibration.js` (`segmentPinchEpisodes`,
`replayPinchContacts`, `measurePinchEpisodes`), couverte par
`tests/unit/test_barehands_pinch_episodes_js.py`. Pur et déterministe : des
images entrent, des épisodes `createPinchEpisode` sortent ; aucun LLM, aucune
horloge, aucun DOM.

**Un flux par piste et par canal.** Les enregistrements de scalaires de l'étape
(`deps.onMeasure`) se groupent par `handTrackId` (à défaut, par latéralité) ;
deux mains ne forment pas un pincement. Chaque flux se découpe ainsi :

1. **Images lisibles** : rapport fini, qualité ≥ `sampleQualityMin` (0,4),
   temps strictement croissant. Une image qui ne l'est pas est un **trou** ;
   deux images lisibles séparées de plus de `episodeGapMs` (150 ms, quatre
   images perdues à 30 images/s) coupent le flux.
2. **Pivots** : un creux n'est un pincement que si le rapport est descendu d'au
   moins `separationMinPalms` (0,12 paume) depuis le sommet précédent **et**
   remonté d'autant après (`zigzagPivots`). C'est le seuil qui refuse déjà
   une calibration inséparable ; le bruit du traqueur (quelques centièmes) ne
   fait jamais un épisode. **La même règle arme l'étape et compte ses
   répétitions** (décision 44) : aucun seuil d'usine n'entre dans la
   segmentation.
3. **Bords**, interpolés entre deux images (à 30 images/s, la grille seule se
   tromperait de 33 ms, soit toute la latence qu'on mesure) :

| Bord | Où |
|---|---|
| ligne de base avant / après | médiane des images du haut de la bande sur `episodeBaselineMs` (200 ms) avant la fermeture / après la réouverture |
| début de la fermeture (`startT`) | le rapport quitte les `episodeEdge` (10 %) du haut de la profondeur |
| début du minimum | il entre dans les 10 % du bas — 10 % de la **plus petite** des deux profondeurs, pour qu'une réouverture partielle ne place pas ce bord au-dessus d'elle |
| début de la réouverture | il en sort |
| fin (`endT`) | il rentre dans les 10 % du haut |

La convention 10-90 % est celle d'un temps de montée : assez loin des
plateaux pour que le bruit n'y déplace pas un bord, assez près pour que la
durée dise le geste. Les seuils suivent **chaque** épisode : ils ne dépendent
ni des seuils d'usine ni de ceux qu'on dérive, sans quoi la mesure changerait
avec le réglage qu'elle doit juger.

**Ce qui n'a pas été vu n'est pas deviné** (`EPISODE_REJECT`, § 12.3) :
`barehands_episode_no_open_before` (le flux commence en pleine fermeture),
`barehands_episode_no_reopen` (il finit avant le retour à la ligne de base),
`barehands_episode_gap` (un trou coupe l'épisode — un trou au milieu du
minimum rend **deux** refus, jamais un épisode recollé),
`barehands_episode_not_measured` (aucune image lisible pour le déplacement,
l'immobilité ou la qualité), plus tout refus de `createPinchEpisode`. Un
épisode refusé est compté et journalisé, jamais émis avec `complete: false` et
des valeurs plausibles : `complete` vaut `true` sur tout ce que ce segmenteur
produit.

**Les latences viennent du vrai détecteur, rejoué.** La page passe au parcours
`pinchChannel(channel, clé)` : un `createPinchChannel` neuf, construit sur
`channelOptionsFor(clé, channel)` du moteur — les surcharges exactes
(réglages vivants + profil) qu'un canal reçoit sous cette clé, lues par
`controller.pinchChannelOptions`. **La clé est celle que le moteur de
pincement a résolue pour la piste** (`trackHandedness`), publiée par la
couture de mesure sous `pinchHandedness` — pas la latéralité du jeton.
Aujourd'hui le contrôleur ne passe aucune latéralité au moteur de pincement :
toute piste y vaut `unknown`, et les seuils calibrés par main **n'atteignent
pas** le moteur. Le rejeu suit le moteur tel qu'il est — il rejoue ce que la
main a vécu, pas ce que le profil promettait —, et le suivra quand la
Slice 04 fera passer le profil ; il n'efface pas l'écart. Le parcours lui repasse les
images de l'étape, **y compris les douteuses** (le moteur les voit comme un
doute, les effacer changerait la latence), avec la confiance de canal et le
rapport 3D que le moteur a appliqués (`primaryConfidence`,
`primaryWorldRatio`… ajoutés à la sélection `KEEP`), et purge une main absente
plus de `lostGraceMs` comme le moteur. Aucune règle du détecteur n'est
recopiée : `pressFrames`, confiance, veto de profondeur, confirmation du
relâchement, relâchement relatif (`releaseDeltaRatio`) et doute sont ceux du
moteur.

- `pressLatencyMs` = premier `down` **dans** l'épisode (`startT` … `endT`) −
  début du minimum. Un contact ouvert avant `startT` appartient à un geste
  précédent : le prêter inventerait une latence.
- `releaseLatencyMs` = son `up` − début de la réouverture, s'il arrive avant
  l'épisode suivant.
- `null` = jamais tranché : appui manqué (un clic de 60 ms à 30 images/s n'a
  qu'une image sous `pressRatio`, `pressFrames = 2` ne le tranche pas — c'est
  la preuve dont la Slice 04 a besoin), ou relâchement collé. Sans appui, rien
  à relâcher.

Les autres champs : `travelPx` = plus grand écart du centre de paume à sa
position au début de l'épisode ; `stillness` et `quality` = médianes sur
l'épisode ; `closingVelocity` = (bord haut − bord bas) / durée de fermeture,
en paumes/s, symétrique pour la réouverture.

### Décision 44 — des seuils dérivés des épisodes : un geste, une voix

`deriveEpisodeHysteresis(épisodes, options, {span, releaseCeiling})`
remplace `deriveHysteresis` (quantiles 10 / 90 sur **toutes** les images), qui
est supprimée. L'ancien calcul pesait chaque geste au nombre d'images qu'il
durait : un pincement tenu deux secondes comptait vingt fois un clic vif de
80 ms, et un utilisateur qui clique vite devait exagérer ses pincements pour
être mesuré.

- **fermé** = médiane des `minRatio` des épisodes complets ;
- **ouvert** = médiane des ouverts d'épisode (`episodeOpen`) : la plus basse
  des deux lignes de base (la réouverture la moins ample doit encore
  relâcher), **sauf** quand elles s'écartent de plus de `episodeEdge` de la
  profondeur — la plus basse est alors une réouverture partielle (double
  pincement sans rouvrir entre les deux : 0,40 pour une main ouverte à 0,80),
  et c'est la plus haute, la vraie main ouverte, qui compte ;
- les seuils se posent dans cette bande comme avant : `pressRatio = fermé +
  bande × pressAt (0,35)`, `releaseRatio = fermé + bande × releaseAt (0,65)`.

Là où l'ancien calcul était juste (pincements appuyés, réguliers), les deux
rendent les mêmes seuils à 0,03 paume près — un test de parité le tient, avec
l'ancienne formule recopiée **dans le test** comme référence.

**Refus, inchangés dans leurs mots** (`STAGE_REASON`, aucun nouveau motif
rangé) :

- moins de `pinchEpisodesMin` (3) épisodes complets → `TOO_FEW_SAMPLES`,
  `samples` = nombre d'épisodes. Trois, parce qu'une médiane de trois écarte un
  geste aberrant et qu'une médiane de deux n'est qu'une moyenne ;
- … sauf si le canal n'a jamais parcouru `separationMinPalms` pendant l'étape
  (étendue entre les centiles 2 et 98) → `NOT_SEPARABLE` : ce n'est pas un
  manque de gestes, c'est l'inséparable ;
- bande < `separationMinPalms` → `NOT_SEPARABLE` ;
- **canal primaire : `releaseRatio < wakeGapMin`** (ancre `TRIAL_ANCHORS` de
  la décision 39). Le relâchement dérivé est **ramené** à `wakeGapMin −
  wakeClearancePalms` (0,46 − 0,02) quand il le dépasse — une borne du moteur,
  pas une valeur inventée, et le verdict le dit (`releaseCapped`). L'ancien
  calcul ne tenait pas cette ancre : une main ouverte à 0,9 dérivait un
  relâchement vers 0,6, au-dessus de la posture de réveil. Le canal secondaire
  n'en répond pas ;
- **hystérésis minimale `hysteresisMinPalms` (0,05)** : ~4,5 mm sur une paume
  de 9 cm, plus du double du tremblement d'un bout de doigt tenu pincé
  (~2 mm), de l'ordre de l'écart qui sépare déjà deux canaux
  (`pinchMarginRatio` 0,12 → 0,06). Sans elle, le plafond laissait 0,018
  d'hystérésis à un utilisateur ordinaire (appui 0,422, relâchement 0,44) :
  un contact qui clignote. L'appui est abaissé à `relâchement − 0,05`
  (`pressCapped`) ; il doit alors rester à `hysteresisMinPalms / 2` (0,025,
  le tremblement d'un doigt tenu pincé) au moins au-dessus du fermé, sinon
  → `OUT_OF_BAND` : minima de 0,36 à 0,40 donnaient un appui à 0,39, qu'un
  pincement sur cinq n'atteignait jamais ;
- **portée de l'appui** : `pressReach` = part des épisodes dont le minimum
  atteint l'appui dérivé. Sous `pressReachMin` (0,9 — un geste sur dix qui ne
  clique pas se remarque), l'étape est mesurée sous l'avertissement
  `barehands_episode_press_out_of_reach`.

**L'étape compte des épisodes, pas des franchissements.** Armer et compter
lisaient le relâchement d'usine (0,42) : une main ouverte à 0,38 était
« armée » au repos et ne comptait jamais un pincement, alors que la dérivation
aurait accepté sa trace. Désormais :

- l'étape **s'arme** quand le canal est descendu de `separationMinPalms` depuis
  un sommet **confirmé** (`pinchEngaged`). L'extrême en cours qu'ajoute le
  zigzag après une montée n'en est pas un : le compter armait l'étape sur une
  main qui **s'ouvre** (pincement tenu pendant la lecture, puis rouvert) ;
- **un essai timide** — le canal bouge d'au moins `separationMinPalms / 2`
  sans atteindre `separationMinPalms` sur la fenêtre récente (`pinchShallow`) —
  ne s'arme pas, mais n'attend pas en silence : l'écran dit « Pincez plus
  franchement : amenez le pouce au contact de l'index, puis rouvrez grand »
  avec le temps qui reste, et au bout de `stageTimeoutMs` l'étape se solde en
  `NOT_SEPARABLE` (`armed: false` au journal), pas en attente sans fin. Une
  main qui s'ouvre ou se ferme franchement n'est pas timide ;
- les images d'avant l'armement (`pinchLookbackMs`, 1,5 s) **amorcent** le flux
  de l'étape : le pincement qui arme est un épisode complet, et « 4 demandés »
  veut dire **quatre épisodes** (`countPinchEpisodes`), pas trois ;
- le dernier épisode est complet dès que la main rentre dans le haut de sa
  bande ; l'étape attend `pinchSettleMs` (300 ms) pour que sa ligne de base
  d'après (200 ms) soit vue, puis découpe ;
- s'il manque alors des épisodes mesurables, elle demande **un pincement de
  plus** (« Encore un pincement, franc et complet »), sous la même échéance ;
- **à l'échéance**, une étape de pincement rend ce qu'elle a mesuré : épisodes
  rangés et journalisés (`final: true`), verdict sur les épisodes — une étape
  dont l'attente de la dernière ligne de base chevauche l'échéance aboutit ;
  sinon `TOO_FEW_SAMPLES` avec le **nombre d'épisodes**, pas « temps écoulé »
  avec un compte d'images.

**Mesuré n'est pas « ça clique ».** Quand le vrai détecteur n'a tranché
**aucun** appui pendant l'étape (veto de profondeur, confiance de canal),
l'étape est mesurée sous l'avertissement `EPISODE_WARNING`
`barehands_episode_press_never_detected` : à l'écran (« mesuré, mais aucun
appui n'a été détecté pendant ces pincements »), au rapport, et dans le
verdict journalisé (`missedPress`, `warnings`). Un seul appui manqué n'est pas
cet avertissement. Les avertissements se cumulent (`EPISODE_WARNING` :
`press_never_detected`, `press_out_of_reach`). Le rapport dit l'unité de son
compte : « mesuré (4 épisode(s)) » pour un pincement, « image(s) » ailleurs.

Le profil garde sa forme v2 : mêmes clés, mêmes paires ; `samples` d'une étape
de pincement compte désormais des épisodes. Les statistiques du parcours lisent
le quantile du contrat (`quantile` du § 12, celui du rejeu) ; la copie locale
qui rabattait `q` sur [0,1] en silence est retirée, un `q` hors bornes se
refuse.

Nouveaux réglages du parcours, refusés hors plage à la construction :
`pinchEpisodesMin` (entier ≥ 1), `pinchSettleMs` ([0, `stageTimeoutMs`[),
`episodeEdge` (]0 ; 0,5[ — au-delà, les bords du minimum et de la fermeture se
croisent), `episodeGapMs` et `episodeBaselineMs` (> 0), `wakeClearancePalms`
([0, `separationMinPalms`[), `hysteresisMinPalms` (]0, `separationMinPalms`[),
`pinchLookbackMs` (> `episodeBaselineMs`), `pressReachMin` (]0, 1]).

Le compte des épisodes se refait à chaque image de l'étape (segmenteur sur le
flux) : mesuré à 0,35 ms pour la dernière image d'une étape de 20 s à 60
images/s et deux mains — l'échéance borne le flux, une segmentation
incrémentale n'achète rien ici.

### Décision 45 — la séance de calibration porte la preuve

Le parcours tient une **séance** (`session()`), ouverte à `start()` et effacée
à `stop()` (décision 41) : aucun objet ad hoc, les formes de la Slice 01.

- `episodes` : les `createPinchEpisode` des étapes de pincement, `ep-N` dans
  l'ordre de la séance, `stage` = l'étape ;
- `measurements` : le **jeu de mesures** (`createMeasurementSet`), une ligne
  par épisode — `press_latency_ms`, `release_latency_ms`,
  `episode_duration_ms`, `episode_min_ratio`, `open_baseline_ratio` (la ligne
  de base que la dérivation lit), `closing_velocity`, `opening_velocity`,
  `episode_travel_px`, `episode_quality`. C'est l'entrée chiffrée des preuves
  et des issues d'essai (décision 38) ;
- `samples` : l'historique `createSessionHistory` de l'enregistreur, où chaque
  épisode dépose `pinch_press` et `pinch_release` (`latencyMs`, `channel`,
  `ref: ep-N`), datés en ms de séance depuis la **première image** — l'horloge
  des images est celle du moteur, pas celle du parcours. Aucun événement pour
  ce que le détecteur n'a pas tranché : un appui manqué se lit sur l'épisode,
  il ne s'invente pas un instant.

L'enregistreur est servi **après** la calibration : il se lit à l'appel. Absent,
épisodes et mesures restent, l'historique manque, et le journal le dit
(`calibration.session_history_unavailable`). Chaque étape de pincement
journalise aussi son chemin normal (`calibration.episodes` : épisodes, refus
par code, appuis manqués, relâchements collés).

### Décision 46 — suivre, vouloir pointer, montrer : trois états

Slice 03 (adaptative). L'Humain a refusé mot pour mot de voir un gros curseur
suivre ses mains pendant qu'il parle. Le traqueur suit toujours **toutes** les
mains ; les moteurs de pincement, de gestes et de captures les lisent toutes,
comme avant ; seul le **dessin** attend une intention. Le pointeur n'est jamais
la source de vérité d'une interaction : un clic, une prise et une cible se
décident sans lui.

**La posture de visée** (`pointingPostureScore`, 0..1, `null` si la main n'est
pas exploitable) n'est pas un nouveau modèle de geste : c'est le C de
`cPoseScore` **prolongé des deux côtés** — vers le pincement (pouce qui se
rapproche de l'index sous la bande du C, jusqu'au contact : aucune borne basse)
et vers l'amorce du geste (écart jusqu'à `aimGapMax`, 1,2 paume, au-delà de la
bande du C ; fusion du 28/09 avec le correctif 89388a0, voir « Le pointeur ne
se montre que pendant la visée ») — index toujours déplié (`wakeIndexMin`),
majeur à l'écart. Le C seul se perdait à 0,46 paume, juste avant le contact.
Restent à zéro : l'écart au-delà de `aimGapMax`, le poing et la main à demi
repliée, le pincement secondaire — et la main ouverte, que le repli ci-dessous
écarte (sur de vraies mains son écart pouce-index, 0,39 à 1,03 paume, tombe
dans la visée).

**Le C qui réveille est le C qui vise** (reprises QA ; décision d'agent 0,
autonomie déléguée par l'Humain). Le C et le pré-pincement ne lisent que le
pouce et l'index : une main plate au repos (doigts serrés, pouce le long de
l'index), une main détendue fléchie de 20 à 30° ou un pouce posé contre
l'index marquaient 0,57 à 1 — un menton posé sur la main montrait un curseur,
et la même main plate **réveillait** la veille (C à 1). Un seul facteur,
`otherFingersFolded`, les sépare d'un C courbé : le plus loin des bouts du
majeur, de l'annulaire et de l'auriculaire, en paumes depuis le poignet, contre
la rampe `pointingFoldStartPalms` (1,45) → `pointingFoldEndPalms` (1,6) — 1
en dessous (doigts courbés), 0 au-delà (main plate : bouts vers 1,8 – 2,0 ;
détendue à 20° : 1,8 ; à 30° : 1,58). Un doigt illisible : 0. Il plafonne :

- la posture de **visée** (`pointingPostureScore`) ;
- la posture du **réveil** (`wakePostureScore` = min(`cPoseScore`, repli)),
  que le guetteur tient, que l'anneau montre, que le rejeu de l'exercice
  négatif relit (`wakePose` de la couture de mesure) et que l'étape du C juge
  (échec nommé « majeur, annulaire et auriculaire restent dépliés… courbez-les
  vers la paume »), ainsi que la posture `c_pose` du moteur de gestes
  (fusion du 28/09 : un seul C partout). La bande de `cPoseScore` elle-même,
  publiée et calibrée, n'est **pas** redéfinie : le facteur se compose
  par-dessus. Vérifié sur dix-sept vraies mains (`test_barehands_real_hands_js`) :
  aucune main ouverte, aucun poing, aucun « OK » ne réveille ni ne montre de
  pointeur.

Tableau vérifié (géométries `posture2` de la QA ; visée / réveil) :

| Main | Visée | Réveil |
|---|---|---|
| plate, pouce le long de l'index (C seul : 1) | 0 | 0 |
| détendue, 20° / 30° par joint | 0 / 0,11 | 0 / 0,11 |
| détendue, pouce posé contre l'index | 0 – 0,11 | 0 – 0,11 |
| C de toute la main, doigts courbés 45° (vue de côté) | 0,65 | 0,65 |
| C à l'index seul, autres doigts ≥ 40°/joint (face) ou ≥ 50° (côté) | 0,67 – 1 | 0,67 – 1 |
| pré-pincement, autres doigts repliés | 1 | — |
| « OK » (pouce vers l'index, trois doigts tendus) | 0 | 0 |

**Ce qui est perdu, délibérément.** Un C de toute la main fléchi de moins de
~45°, et un C à l'index seul dont les autres doigts ne sont fléchis que de
30°/joint, portent leurs bouts **à la même distance** qu'une main détendue à
20–30° (1,58 – 1,9 paume) : la portée ne les sépare pas, et entre les deux la
reprise rejette la main détendue. Ils ne visent ni ne réveillent ; la
démonstration et la consigne du C (« les trois autres doigts restent
repliés ») le demandaient déjà. Le « OK » ne vise pas avant le contact : son
jeton apparaît à l'approche du pincement (`pinching`), qui engage — voulu.

**La machine** (`createPointingIntent`, une par main, pure, horloge injectée) :
`none → candidate → pointing`.

| Transition | Condition | Pourquoi |
|---|---|---|
| `none → candidate` | score d'entrée ≥ `pointingEnterScore` (0,5) ; le chronomètre d'entrée démarre | score d'entrée = posture × (`pointingMotionFloor` + (1 − plancher) × immobilité) : une main qui file en travers du champ ne vise pas ; nul si la qualité est sous le plancher (on n'entre pas sur une main qu'on ne croit pas) |
| `candidate → pointing` | score d'entrée tenu `pointingEnterMs` (150 ms) **d'affilée** : une image sous `pointingEnterScore` remet le chronomètre à zéro | un C qui passe ne dessine rien |
| `candidate → none` | score d'entrée < `pointingExitScore` (0,3) ; entre les deux seuils, la candidate reste, chronomètre à zéro | hystérésis de valeur |
| `pointing` tenu | **posture** ≥ `pointingExitScore` | ni la vitesse ni une image douteuse ne font disparaître un curseur établi : viser vite n'est pas renoncer |
| `pointing → none` | posture sous `pointingExitScore`, ou main absente, pendant `pointingExitMs` (300 ms) | hystérésis de temps ; un trou d'observation plus long que `pointingExitMs` se lit comme une perte (le temps non observé n'atteste rien, même règle que le réveil) |
| `* → pointing` | la main **pince** (contact `pinching`/`pressed`) ou **tient une capture** | un geste en cours doit se voir |

Les durées sont en millisecondes et le premier instant ne crédite rien : la
même suite d'états de 15 à 120 images/s, chaque transition à deux périodes
d'image près au plus — l'instant où la perte commence, puis celui où sa durée
est atteinte, sont chacun lus sur une image (test). Les cinq
réglages sont des clés d'essai (décision 39, famille `pointing`, lecteur
`createPointingIntent`), reconfigurées à chaud par `configure` du contrôleur ;
la cause `pointer_shown_without_intent` les cite (`pointingEnterScore`,
`pointingEnterMs`, `pointingMotionFloor`). Invariant de paire :
`pointingExitScore ≤ pointingEnterScore` (`options()` et `TRIAL_INVARIANTS`).

**Ce qui est dessiné**, par cycle de vie et intention :

| Cycle de vie | Main suivie sans intention | Candidate | Pointe (ou pince, ou tient) |
|---|---|---|---|
| `SLEEP` | rien (pastille `MAINS · VEILLE`) ; une main **pas crue** qui forme le C : anneau pâle immobile et pastille `MAINS · VEILLE · rapprochez la main` | anneau de réveil + pourcentage | anneau + pourcentage |
| `ACTIVE` | **aucun jeton**, aucun bord de fenêtre survolé ; la pastille compte la main (`MAINS · 1`) et la lecture de diagnostic la liste | aucun jeton | jeton (pâle si la qualité tombe sous le plancher) ; survol des zones (décision 3 bis) |

En veille la posture est celle **du réveil** (le C, celle qui fait avancer
l'anneau) et l'immobilité n'est pas mesurée : l'anneau apparaît quand la
posture de réveil commence — **ou dès que le maintien a progressé**, quels
que soient les réglages : sous des essais permis (`wakeScore` 0,3,
`pointingEnterScore` 0,9) la veille réveillait sans anneau, et rien ne doit se
passer en silence — et s'efface quand elle se perd. Une main simplement vue
ne dessine rien.

**Réglages vivants.** `configure` du contrôleur atteint les deux machines
d'intention **et reconstruit le guetteur de réveil quand un de ses réglages
change** (`wakeHoldMs`, `wakeGraceMs`, `wakeScore` : un maintien en cours est
alors perdu ; tout autre réglage le laisse tenir) ; les scores de
posture (`cPoseScore` en veille, `pointingPostureScore` en interaction) lisent
les options vivantes. Le rejeu de la calibration (`wakeDetector()`) et le
guetteur réel ont donc la même source. Plancher d'essai de `pointingExitMs` :
200 ms, la cadence du guetteur de veille. La veille et
l'interaction ont chacune leur machine : une main qui visait avant la veille ne
se réveille pas en train de viser.

**Nettoyage.** Veille, réveil, extinction : chaque intention établie se termine
et chaque curseur affiché disparaît, **en le disant**. Une main perdue garde son
intention `pointingExitMs` (un trou d'une image ne fait pas clignoter le
curseur), puis la perd.

**Télémétrie.** Le contrôleur émet, aux transitions et par la couture
`deps.onSessionEvent` (posée par la page **pendant la calibration seulement**,
comme `onMeasure`), les événements du vocabulaire `SESSION_EVENT` :
`pointing_intent_start`/`_end` (avec `score`) et `pointer_shown`/`_hidden`.
La calibration les range dans l'historique de séance (`observe`). La couture de
mesure publie en plus, par main, `pointingScore`, `pointing`, `pointerShown`,
et les décisions du moteur qu'un exercice négatif compte : `pressed`,
`secondaryPressed` (contact tenu par canal), `targeted` (une cible résolue),
`wakePose` (la posture du réveil).
Des scalaires et des booléens : la décision 32 tient. `controller.pointing()`
lit l'état de chaque main sans caméra ; le panneau de diagnostic l'affiche
(`vise pointing`).

Implémentation : `pointingPostureScore`, `createPointingIntent`,
`POINTING_STATE`, `POINTING_EVENT` (recopie des noms du contrat, tenue par
parité) dans `control_center_barehands.js` ; tests
`tests/unit/test_barehands_pointing_intent_js.py`.

### Décision 47 — l'exercice « Bouger sans cliquer »

Slice 03 (adaptative). Les exemples négatifs de la décision 36 ont maintenant
un producteur : un septième écran d'exercice, **joué en dernier** (l'utilisateur
sait alors ce qu'est un pincement), deux temps sur le modèle de la fenêtre —
même coque, même rail, même « Passer ce temps », mêmes phases
`INTRO → ARMED → RUNNING → RESULT`.

| Temps | Étape | S'arme quand | Se solde quand | Faux par construction |
|---|---|---|---|---|
| 7A · Bouger librement | `natural_motion` | une main sûre est vue | `negativeMs` (8 s) d'exposition | `false_press`, `false_secondary_press`, `unintended_wake`, `unintended_target`, `unintended_pointer` |
| 7B · Viser sans cliquer | `aim_no_click` | le jeton est à l'écran | le jeton posé `negativeDwellMs` (600 ms) sur chacun des trois points, sans pincer | `false_press`, `false_secondary_press`, `unintended_target` |

En 7B le curseur est **voulu** et la posture de visée est celle du réveil :
ni `unintended_pointer` ni `unintended_wake` n'y sont des fautes.

**Ce qui se compte, et d'où.** Les fronts montants, par main, de ce que le
**vrai moteur** a décidé : `pressed` (appui primaire), `secondaryPressed`,
`targeted` (acquisition d'une cible). Un curseur non voulu est l'événement
`pointer_shown` du contrôleur. Un réveil non voulu se compte en **rejouant le
vrai guetteur** (`wakeDetector()`, options vivantes du moteur, dépendance
exigée à la construction comme `pinchChannel`) sur la posture du réveil
(`wakePose`) des mains
que la veille aurait crues, à la cadence de la veille (`wakeIntervalMs`). Aucune
copie de détecteur : les mêmes images rendent les mêmes comptes (test).

**Chaque faux événement** est un `createFalseEvent` (`ng-N`, `falseKind`,
`stage`, `exerciseRef` `ex-N`, `sampleRef` — l'échantillon de séance qui le
montre : `pinch_press` avec son canal, `target_changed`, `wake_confirmed`, ou le
`pointer_shown` observé), plus un échantillon `false_event` qui le désigne. La
séance les rend (`session().falseEvents`).

**Les taux** : à la fin d'un temps, une ligne du jeu de mesures sous la
référence de l'exercice (`ex-N`, ajouté à `MEASUREMENT_REFS` — règle
d'extension) : `false_press_rate`, `false_secondary_press_rate`,
`unintended_target_rate`, et en 7A `unintended_wake_rate`,
`unintended_pointer_rate`, **par minute d'exposition** — le temps où une main
sûre était devant la caméra (trous de plus de `negativeGapMs`, 250 ms,
exclus), pas le temps écoulé. Le rapport donne les comptes en clair
(« mesuré (8 s d'exposition) — 2 faux appui(s), 1 curseur(s) affiché(s) sans
visée »), le journal `calibration.negatives` les comptes, l'exposition et les
taux. Des faux événements ne sont **pas** un échec de l'étape : ils sont sa
mesure. Rien ne devient un seuil du profil.

**Échéance.** `stageTimeoutMs` court comme ailleurs. À l'échéance, une
exposition d'au moins `negativeMinMs` (3 s) rend son verdict ; en dessous,
`barehands_stage_too_few_samples` (« trop peu de mouvement devant la caméra »),
ou `barehands_stage_no_hand` sans aucune image. Paire dangereuse n° 19 :
`negativeMinMs` dans ]0, `negativeMs`] et sous `stageTimeoutMs`, refusée à la
construction.

**Compatibilité du profil.** `STAGE` gagne `natural_motion` et `aim_no_click`
**en fin** de vocabulaire (miroir `barehands_profile.STAGES`). Le profil reste
en version 2 : un profil enregistré avant se relit, ces deux étapes valant
`skipped` (`normalizeProfile`, `_load_stage`) ; une charge sans elles
s'enregistre. Le parcours compte désormais **sept exercices, huit écrans
(rapport compris), neuf étapes mesurées**.

Rien de brut n'est gardé : la séance vit en mémoire le temps du parcours et
s'efface à `stop()` (décision 41).

### Décision 48 — le profil d'essai : trois couches, un seul chemin

Slice 04 (adaptative). Un essai se fait **à chaud, sans rien ranger**, se
défait exactement, et ne se range que sur « accepter ». Implémentation :
`composeEffective`, `readTrialValue` et `createTrialManager` dans le bloc pur de
`control_center_barehands.js` (le gestionnaire vit **dans la page**, là où vit
le moteur — READINESS D2) ; tests `tests/unit/test_barehands_trial_profile_js.py`.

**Un seul chemin vers le moteur.** `travelSlopFor`, `applyToEngine`,
`applyProfile` et la lecture du profil dans `handOverrides` sont remplacés par
`composeEffective({contracts, settings, profile, trial, session,
viewportWidth})`, câblée par `createEffectivePath` (bloc pur : la page le
construit avant le contrôleur, et les tests l'exercent sur un vrai contrôleur
qui suit une vraie main). La composition rend ses couches séparées —
`layers.saved` (réglages v2, seuils par main, `tuning`, `travelSlopNorm`),
`layers.trial` (le delta de la séance), `layers.session` (les deux portes
console sans persistance, `targetAssistance()` et `targetPreview()`, qui
passaient à côté de la composition et étaient défaites par la suivante ; un
réglage enregistré sur la même clé les efface), `layers.effective` (par main, à plat,
dans le vocabulaire de `TRIAL_KEYS`) — et ce que chaque lecteur reçoit :
`engine` (`controller.configure`, **toutes** les clés, défaut compris, pour
qu'un retour arrière rende vraiment la valeur d'avant), `hands`
(`handOverrides`), `interaction` (assistance, bandes de zone, outil, aperçu),
`overlay`.

**Préséance**, par clé, et par main et par canal pour les seuils :

| Clé | Ordre |
|---|---|
| seuils (`pressRatio`, `releaseRatio`, `secondary*`) | essai > paire mesurée de la main > `tuning` (mains sans mesure) > défaut du moteur |
| clés `tuning` | essai > `tuning` > défaut |
| `clickSlopPx` / `dragSlopPx` | essai (valeur effective telle quelle) > borne(base ÷ `sensitivity`) |
| `assistance` | essai > session > réglage |
| `targetPreview` | session > réglage |
| `sleepTimeoutMs`, outil, aperçu, diagnostic | réglage |

Un essai de `pressRatio` s'applique à **toutes** les mains (le seuil par main
l'écrasait, constat de la Slice 01). Il se valide contre la base **de chaque
main** : un `pressRatio` au-dessus du relâchement mesuré de la main gauche se
refuse, avec la latéralité dans l'erreur.

**Clic / glissement, indépendants.** Base : `tuning` sinon `travelSlopNorm ×
largeur` sinon défaut ; un glissement jamais réglé garde le rapport d'usine au
clic **mesuré** (un défaut dérivé, plus un verrou). Effectif : base ÷
`sensitivity`, **borné** dans les bornes d'essai 3 – 48 / 6 – 104 px — celles
que `sensitivity` atteignait déjà sur 12 / 26. Plus aucune combinaison
enregistrée ne sort de ce qu'un essai sait représenter (QA : sensibilité 0,25 +
`travelSlopNorm` calibré rendait 107 / 233 px et refusait chaque essai de
`dragSlopPx`). Une note `slop_bounded` le dit ; un glissement rangé plus court
qu'un clic mesuré est relevé au clic (`drag_raised_to_click`) : l'invariant
`clickSlopPx ≤ dragSlopPx` du moteur tient. Changement de conduite assumé :
sous une sensibilité basse avec une mesure large, la tolérance plafonne à 48 /
104 px.

**Chaque clé annoncée a un lecteur vivant.** Le filtre du jeton et
l'immobilité (`createHandTracker.configure`, `configure`/`options` sur
`createPointerFilter` et `createStillness`) et les bandes de zone
(`createTargetResolver.configure`, `interaction.configureTargets`) ne se
reconfiguraient pas à chaud avant cette Slice : `minCutoffHz`, `betaCutoff`,
`stillSpeedPx`, `moveSpeedPx`, `targetZonePx`, `targetZoneHoldPx` étaient
annoncées sans effet. `controller.options().readback` relit chaque clé chez
**son** lecteur (gabarit par latéralité **et** mains suivies pour le
pincement, **et** le détecteur de compatibilité du traqueur ; le filtre et
l'immobilité de chaque main ; les deux machines d'intention ; le guetteur de
réveil **vivant** — `wake.options()`, comparé aux options du contrôleur — ; les
postures) ;
`interaction.targetOptions()` pour la cible. `jitterPx` reste non annoncé
(`reader: null`), `reachNorm` hors table ; tous deux quittent
`PROFILE_CALIBRATING_KEYS` (§ 10). Toute clé lue par le moteur a désormais un
rangement (refus au chargement du contrat sinon).

**Les seuils par main atteignent enfin le moteur** (correctif de conduite). La
couture `observed` ne portait aucune latéralité : le moteur de pincement
résolvait toute piste sous `unknown`, et les seuils des seaux `left`/`right` —
ceux que la calibration écrit — n'étaient jamais appliqués. Le contrôleur passe
maintenant `token.handedness`. Si le vote change en cours de piste, le
changement de clé **attend que les deux canaux soient ouverts** (reprise QA :
reconfigurer sous un doigt pincé relâchait le contact et émettait `up:click` —
une main tenue à 0,38, pincée sous le seuil de la droite 0,45, se lisait
ouverte sous celui de la gauche 0,3). `trackHandedness` rend la clé
**appliquée** ; le rejeu de la calibration (décision 43) la suit **image par
image** (`replayPinchContacts`, `options()` d'un canal neuf de la nouvelle clé)
et, par la même règle, n'en change pas tant que son canal n'est pas ouvert.

**Le détecteur de compatibilité du traqueur** (`createPinchDetector` dans
`createHandTracker`, qui décide l'état du jeton et **gèle l'ancre de visée** au
début d'un pincement) lit les mêmes seuils composés de la main que le moteur de
pincement (`handOverrides(latéralité, 'primary')`, même règle de latéralité) et
se reconfigure en place ; sur les seuils d'usine, une main calibrée à 0,2 voyait
son ancre gelée dès 0,28.

**`JarvisBarehands.trial`.**

| Appel | Effet | Reçu |
|---|---|---|
| `apply(patch)` | `validateTrialPatch` contre la base effective de chaque main, composition, `pushEffective`, **relecture** | `{ok, code, applied, rejected, trialId, appliedAt, notes}` — `applied` = valeurs relues ; un nombre, ou `{left, right, unknown}` si les mains diffèrent |
| `rollback()` / `rollback({all:true})` | défait le dernier essai / tous ; l'état effectif d'avant revient et se relit | `{ok, code, applied, rejected, trialId, undone, appliedAt}` |
| `discard(raison)` | = `rollback({all:true})`, sans refus s'il n'y a rien | idem |
| `accept()` | range **exactement** le delta — un seuil dans chaque seau de main **dont la paire est mesurée** (la seule clé essayée ; l'hystérésis est revérifiée), et dans `tuning` pour les mains sans mesure (jamais une fausse « paire mesurée » faite d'un défaut) ; les autres clés dans `tuning` (tolérances × `sensitivity`) ; `assistance` dans les réglages v2 — par `saveProfile` et `saveSettings`, les portes de l'écran, sans leurs toasts : **un** toast d'issue | `{ok, code, accepted, applied, rejected, trialId, appliedAt}` ; en échec `{stage, cause:{code, message}, compensated}` |
| `status()` | les trois couches, les sources, les notes | — |
| `history()` | les 50 dernières opérations, refus compris | — |

Codes : ceux de `validateTrialPatch` (`barehands_trial_key_unknown`,
`_key_not_wired`, `_value_invalid`, `_value_out_of_bounds`, `_patch_empty`,
`_patch_invalid`, `_patch_too_wide`, `_invariant_violated`), plus
`barehands_trial_busy`, `_compose_failed`, `_engine_refused`,
`_readback_mismatch` (le moteur ne tient pas la valeur : l'essai est défait),
`_nothing_to_rollback`, `_rollback_failed`, `_nothing_to_accept`,
`_profile_unreadable` (profil non relu : on n'écrase pas l'inconnu),
`_key_not_persistable`, `_accept_invalid` (la valeur ne se rangerait pas telle
quelle), `_accept_failed` (`stage: profile|settings` ; si les réglages
échouent après le profil, le profil d'avant est réécrit et `compensated` le
dit), `_accept_readback_mismatch`. Un échec ne touche pas à l'enregistré et
laisse l'essai en cours. Chaque opération se journalise
(`barehands.trial_applied`, `_rolled_back`, `_accepted`, `_*_refused`) dans la
console avec la convention du module (`[barehands] événement {json}`) ; le
niveau `error` (restauration ratée, relecture démentie après acceptation) part
aussi sur `/api/barehands/failures` (`runtime/errors.jsonl`, Error Logs) — ce
dépôt n'a pas d'`obsClientLog`.

**Éphémère.** Le delta vit en mémoire de la page : un rechargement repart de
l'enregistré, une sortie de calibration (enregistrée ou annulée) sans
acceptation le défait (`trials.discard`). Une recalibration garde le `tuning`
enregistré **clé par clé** (le parcours rend un `tuning` entier à `null` : une
valeur de la charge utile gagne, sinon la valeur enregistrée reste), sauf
`clickSlopPx` quand elle mesure un `travelSlopNorm`
(`barehands.tuning_superseded`). Hors séance de calibration, `trial.apply`,
`rollback` et `accept` refusent `barehands_calibration_inactive` ; le gestionnaire
nu reste sous `adapters.trials` — décision 54 (Slice 06). Un profil d'une version plus récente est
archivé par le serveur avant d'être remplacé, comme toute écriture de profil.

**30 images/s.** Un clic de ~60 ms n'offre qu'une image sous le seuil
d'appui : `pressFrames = 2` le manque. `pressFrames` (1 – 4) est une clé
d'essai rangeable ; un essai à 1 le fait passer (test synthétique). Un compte
d'images vaut deux fois moins de temps à 60 images/s — l'agent (Slice 06) doit
le savoir ; une confirmation d'appui en millisecondes n'a pas été ajoutée.

**L'aide lit le moteur.** La carte d'aide annonçait la constante
`WAKE_HOLD_MS` ; elle relit `JarvisBarehands.engine().wakeHoldMs` à chaque
ouverture (« tenez 1,5 seconde »).

Hors de cette Slice : un `settings_set barehands.*` côté serveur n'atteint
toujours la page qu'au rechargement ; les reçus n'ont pas encore de surface
visible (Slices 06 et 07).

### Décision 49 — la présélection : une décision, bornée par les voisines

Slice 05 (adaptative). Avant le pincement, la main qui **vise** voit quelle
cible serait prise — étoiles comprises — et la descente fige **cette**
cible-là. Implémentation : `decideTarget` et `createTargetTelemetry`,
`createSelectionObserver` dans le bloc pur de `control_center_barehands.js`
(le résolveur de la Slice 05 V1, étendu, pas doublé) ; la clé de page et
l'anneau d'étoile dans `control_center_barehands_target.js` ;
`createSelectionExercise` et l'étape de visée dans
`control_center_barehands_calibration.js`. Tests :
`tests/unit/test_barehands_preselection_js.py`.

**Ce qui se présélectionne.** Sous une intention de pointer établie
(`token.pointing === true`, décision 46), le survol (état `hover` du résolveur,
décision 3 bis) se dessine pour **toute** cible actionnable : étoile `point` ou
`signal`, capsule, fenêtre, bouton, lien, onglet, champ, carte. Ce qui a des
zones garde son survol d'avant, y compris sans `pointing` ; le reste n'a rien
sans intention (décision 3 intacte : une main qui passe ne s'annonce rien). Le
dessin est celui de la décision 3 bis, à voix basse (`data-hover="1"`). Une
étoile se présélectionne par un **anneau posé autour** (`inset: -5px`, sans
fond, forme portée par `data-representation`) et son **nom dessous** — un
cadre posé sur une marque de 8 px la cacherait. L'anneau de survol d'une
étoile se **voit** (reprise QA) : pleine opacité, trait plein à 90 % et
liseré sombre (plus de 3:1 sur la scène), sans halo large ni fond. Le nom
ne couvre jamais une autre candidate (`nameSide`) : dessous, sinon dessus,
sinon pas de nom — l'anneau seul. Sous survol, seul un objet de
scène est nommé (un bouton porte déjà son texte) ; sous intention de pincer,
tout ce qui va être saisi est nommé, comme avant. **Une étoile n'a toujours
pas de zones** : un `point` ou un `signal` se présélectionne par son corps,
même visé au coin (`hasManipulationZones` inchangé). **Le jeton ne bouge
jamais** : la présélection montre, elle ne déplace pas le pointeur.

**Les conteneurs** (reprise QA). Un élément ni bouton, ni lien, ni onglet, ni
objet de scène, d'au moins `CONTAINER_MIN_AREA_PX` (48 000 px², ≈ 300 × 160)
— un fil de temps `tabindex` de 1440 × 807, un panneau — est un **conteneur**
(`survey` le marque `container`). Il ne se présélectionne jamais sous survol,
et le résolveur décide d'abord entre les cibles ordinaires : un conteneur
n'est pris que s'il n'y en a aucune à portée (jamais pour trancher une
ambiguïté, raison `container`). Un bouton qu'il contient reçoit donc
l'assistance au lieu d'être masqué par « l'intérieur gagne ».

**Une seule décision.** L'aperçu (survol puis approche) et la prise (première
image `pressed`) sont rendus par le **même** `decideTarget`, sous la **même**
tenue (la clé de l'image d'avant, survol compris : `held` suit la main d'un
état à l'autre). La décision est **idempotente** : au même point, la descente
rend la cible que l'aperçu montrait, quelle qu'ait été l'histoire du jeton —
propriété vérifiée sur 400 tirages de voisines, plus le chemin complet de la
page. **Un saut du jeton ne porte pas la tenue** (reprise QA). Pendant
l'approche — rapport de pincement qui descend, contact encore ouvert — le bout
de l'index dérive vers le pouce et le jeton le suit (le traqueur est celui de
V1 : un gel de l'approche, essayé puis retiré, faisait bégayer la visée
ordinaire, le rapport tremblant de 0,02 d'une image à l'autre). La
présélection peut donc passer sur la voisine ; au passage à `pinching`, le
jeton revient d'un bond à l'ancre. Le résolveur ne porte **pas** la tenue à
travers un pas de plus de `min(targetSwitchPx, 6 px)` (`TARGET_HOLD_JUMP_PX`)
en une image : la cible se rejuge sur place, et la descente prend celle sous
l'ancre — A, comme avant la Slice 05. Un tremblement de main posée (±2 px)
reste sous ce pas. Sur la **frontière** commune de deux cibles qui se
touchent, la décision suit le pixel à chaque image (l'intérieur gagne) :
l'aperçu le montre en direct, et la prise est la décision de l'image de la
descente.

**La règle, dans cet ordre** (candidates classées par distance, à égalité la
première citée — celle du dessus) :

1. **l'intérieur gagne toujours** : un point dans le cadre d'une cible la
   prend. Ni la tenue ni l'assistance ne peuvent voler une cible qu'on touche ;
2. **la tenue** : dans l'espace entre les cibles, la cible de l'image d'avant
   reste tant qu'elle est à portée, que le jeton n'a pas sauté (ci-dessus),
   qu'aucune voisine n'est plus proche de `targetSwitchPx` (8 px) ou plus,
   que la voisine est à plus de 2 px (`TARGET_HOLD_FLOOR_PX`), **et** qu'elle
   n'est pas deux fois plus proche (`d(voisine) ≥ targetHoldRatio ×
   d(tenue)`, 0,5). **Prise et lâcher ont deux seuils** : une prise hors
   cadre à `d1 / d2 ≤ 0,8`, un lâcher sous 0,5 — entre les deux, rien ne
   bascule. Mesuré sur 100 images de tremblement ±2 px au milieu de deux
   étoiles de 16 px, arrivée depuis A : aucune bascule de 12 à 40 px
   d'écart ; à 8 px d'écart, le milieu n'est qu'à 4 px de chaque étoile et le
   plancher de 2 px lâche au pire du tremblement (±1 px : aucune bascule) ; à
   4 px, le jeton passe d'un intérieur à l'autre, l'intérieur gagne. La tenue
   ne vole jamais la voisine : à 1 px de B, B, quel que soit le réglage
   (plafond d'essai `targetSwitchPx` 12 px). Avant la reprise, prise et lâcher
   tombaient au même rapport (0,8) et le milieu clignotait (22 à 48
   changements pour 100 images sous 36 px d'écart) ;
3. **une nouvelle prise hors cadre** exige la portée (`targetAssistPx × 2 ×
   assistance`, 24 px par défaut) **et** `ambiguïté = d1 / d2 ≤
   targetAmbiguityMax` (0,8), `d2` étant la voisine **distincte** la plus
   proche. Sinon rien : entre deux voisines presque équidistantes il n'y a pas
   de bonne réponse, et en inventer une serait la zone de prise invisible qui
   vole la voisine.

`ambiguïté` rendue = `min(1, d(choisie) / d(voisine))`, 0 à l'intérieur ou
sans voisine dans la fenêtre de recherche. La collecte cherche les voisines
jusqu'à `portée / targetAmbiguityMax` (`searchRadius`) : une voisine plus loin
ne peut rendre aucune prise ambiguë (`d2 > portée / borne ≥ d1 / borne`). La
portée maximale reste 48 px (assistance 1) : aucune zone invisible au-delà.
Chaque décision, refus compris (`ambiguous`, `out_of_reach`), est lisible par
`resolver.decisions()` : `{reason, key, distancePx, ambiguity, reachPx,
switched, acquired}`.

**L'identité que la tenue suit** : `targetIdentity` — `o:<objectId>` pour un
objet de scène, une **clé de page** (`e:<n>`, table faible, tant que l'élément
vit) pour un contrôle du DOM, posée par la collecte (`survey`). Une poignée de
page, jamais persistée ni tracée.

**Réglage par essai** (règle d'extension de la décision 48) : `targetSwitchPx`,
`targetAmbiguityMax` et `targetHoldRatio` sont trois clés d'essai (famille `target`), rangées dans
`tuning` (miroir `barehands_profile.TUNING_BOUNDS`), composées par
`composeEffective` avec les bandes de zone (`TARGET_TRIAL_KEYS`), poussées par
`configureTargets` et relues par `targetOptions()`. La portée reste
`assistance`, un réglage. `configure` du résolveur part des options
**courantes** : régler les bandes ne remet plus la borne à l'usine.

**Télémétrie** (décision 34, sans vocabulaire nouveau) : aux transitions
seulement, `target_preview` (une cible présélectionnée là où il n'y en avait
pas), `target_changed` (bascule d'une cible à une autre), `capture_start` (la
descente fige une cible). `createTargetTelemetry` les produit depuis les
décisions, la page les pose sur la couture de séance pendant la calibration
seulement. Chacun porte canal, fente, région, `distancePx`, `score` (=
ambiguïté) et deux champs ajoutés à `BLANK_SESSION_EVENT` de l'enregistreur :
`targetKind` (vocabulaire fermé des traces, `TRACE_KINDS`) et `expected`
(booléen : la cible attendue d'un exercice, `null` hors exercice). Jamais
d'`objectId`, de clé de page, de `handTrackId` ni de libellé — **à la source**
(`createTargetTelemetry` ne les met pas dans l'événement), pas seulement par la
liste blanche.

**Mesurer pour régler : l'exercice de sélection.** Quand la page prête un
banc de sélection (`selection`, portes `open` / `drain` / `close`), l'étape
« Viser et cliquer » joue quatre manches de **vraies** étoiles
(`SELECTION_ROUNDS`, en pixels autour des emplacements de `AIM_SPOTS`) : une
**petite** étoile seule (12 px), **deux voisines** (20 px, 12 px d'écart), un
**groupe** serré de quatre, une étoile **mobile** (glisse de ±60 px en 3,6 s,
immobile sous « mouvement réduit ») près d'une voisine fixe. L'étoile attendue
porte un repère en pointillé, plus fin et plus large que l'anneau ; l'anneau
plein de la présélection dit laquelle serait prise. **Aucun nom** (reprise
QA) : un libellé « Étoile à prendre » devenait l'étiquette de la présélection
et donnait la réponse — les étoiles de l'exercice n'ont ni libellé ni texte,
la couche est `aria-hidden` (la consigne de la coque dit quoi faire). **Aperçu
forcé** : avec « Aperçu de la cible » éteint (décision 24), l'anneau
disparaissait et l'exercice mesurait autre chose ; le banc le **force** le
temps de ses manches (`forcePreview`), à part du réglage : le dessin vaut
`réglage || forcé`, et la fin de l'exercice retire le forçage sans rien
remettre (`calibration.selection_preview_forced` / `_restored` au journal).
Un **changement** du réglage pendant les manches (écran, console, voix) est
le choix de l'utilisateur : il fait tomber le forçage
(`calibration.selection_preview_released`) et la sortie ne le défait pas.
Une composition qui repousse la même valeur (un essai) ne touche pas au
forçage. Le banc de la page pose de vrais nœuds `.sc-node` `point` hors
scène (jamais enregistrés), lit les décisions du vrai résolveur
(`observeTargets`) et en tire des faits (`createSelectionObserver` : `press`
avec `outcome` `expected` / `other` / `none`, `switch`, `ambiguous`). Une
manche avance au **relâchement** d'une bonne prise ; une mauvaise étoile ou un
pincement dans le vide le disent et gardent la manche ;
`selectionAttemptsMax` (3) ratés la passent. Le verdict range une ligne de
mesures sous la référence d'exercice (`ex-N`) :

| métrique | ce qu'elle compte |
|---|---|
| `wrong_target_count` | pincements qui ont figé une **autre** étoile (assistance trop forte, tenue trop large) |
| `missed_click_count` | pincements qui n'ont rien figé (assistance trop faible, borne trop stricte) |
| `target_ambiguity` | ambiguïté moyenne au moment des pincements |
| `reacquisition_count` | bascules de la présélection entre deux cibles |
| `acquisition_ms` | médiane, de l'ouverture d'une manche à la bonne prise |

La ligne existe même à l'échéance (des erreurs sont une mesure), le rapport
les dit en clair, et la course du clic (tolérance clic / glissement) n'est
mesurée que sur une bonne prise. Sans banc — c'est le cas de tous les tests
historiques —, l'étape joue ses trois points d'avant. Ces mesures comparées
avant / après un essai (`resolveTrialOutcome`, décision 38) disent si
`assistance`, `targetSwitchPx` ou `targetAmbiguityMax` a amélioré la
sélection ; la boucle revue / ajustement est la Slice 07.

### Décision 50 — l'agent de calibration est le cerveau, en mode calibration

Slice 06 (adaptative), READINESS D1-D3. Le cerveau est le CLI Claude ; ses
outils MCP sont fixés **au lancement** (`--mcp-config`). Un « agent de
calibration » séparé, muni de ses propres outils le temps d'une séance,
n'existe donc pas : c'est le cerveau existant qui passe en **mode
calibration**, sur le patron du mode présentation (`docs/interaction-mode.md`)
— un drapeau par tour, une consigne apposée au tour, une porte tenue par le
runtime, une table de capacités fermée.

- **La séance vit dans la page** (décision 41) : mesures, retours, preuves,
  hypothèses, essais, accords. Module `control_center_barehands_calibration_agent.js`
  (`createCalibrationAgentSession`), ouvert avec la calibration
  (`startCalibration` → `openAgentSession`), fermé avec elle (`onSaved`,
  `onCancelled`, donc aussi Échap, la croix et `exit_overlay`).
- **Le serveur sait qu'elle existe**, et rien de plus : la page la **déclare**
  (`POST /api/barehands/calibration-session` `{session, active, exercise}`),
  la confirme toutes les 10 s (`HEARTBEAT_S`) et la ferme ;
  `CalibrationSessionRegistry` (`jarvis/runtime/barehands_calibration.py`)
  l'échoit seule après 30 s sans battement (`SESSION_TTL_S`) — un onglet tué ne
  laisse pas le cerveau en mode calibration. Route gardée comme le canal
  (`READ_GUARDED_ROUTES`), refusée Bare Hands éteint (`barehands_disabled`).
  **Une séance à la fois** : tant qu'elle vit, une autre page qui déclare la
  sienne est refusée (`barehands_calibration_session_busy`, 409) ; cette page
  garde sa calibration, sans agent — ses portes `calibration_*` refusent tant
  que le serveur ne lui a pas accordé la séance (`reporter.held()`), si bien
  qu'une commande remise par le long-poll au mauvais onglet n'y est pas
  appliquée. **Et elle ne lui est plus remise** (reprise QA réelle : un second
  onglet inactif prenait cinq commandes sur six et les refusait) : la page
  tenante présente l'identifiant de sa séance à son long-poll
  (`?calibration=`), et le courtier ne remet une commande `calibration_*` qu'au
  long-poll qui présente l'identifiant de la séance tenue ; les commandes de
  cycle de vie gardent leur remise d'avant. Quand la séance est tenue ou
  lâchée, la page coupe son long-poll en cours et le rouvre avec (ou sans)
  l'identifiant (`resync`, sans compter une panne). Refusée comme second onglet,
  la page le dit une fois, dans la coque (« La calibration vocale est active
  dans un autre onglet »), sans rien écrire dans Error Logs ; Bare Hands éteint
  ailleurs, elle ferme sa calibration (sortie ordinaire : l'essai non gardé est
  défait) et cesse de battre. **La séance se ferme tout de suite** quand Bare Hands s'éteint
  (écriture de l'interrupteur, ou premier tour du cerveau qui le voit éteint)
  et quand la page se ferme (`pagehide` → `navigator.sendBeacon`, corps
  `text/plain` — un type « simple » que Chrome ne refuse pas —, lu comme du JSON
  strict par le serveur), sans attendre
  l'échéance. **Le battement porte l'essai en cours** (`trial` : `tr-N` ou
  `null`) : une séance recréée (échéance, Control Center redémarré) ou un
  battement qui voit un autre essai rouvre la fenêtre d'accord **à cet
  instant** — les horloges de la page et du serveur ne se traduisent pas, donc
  on ne remonte jamais le temps ; `null` la ferme.
  `GET` la même route rend `{active, session, exercise, age_ms,
  expires_in_ms, trial}` (8 caractères de l'identifiant, jamais plus).
- **Le parcours parle à l'assistant** (retour utilisateur du 28/09 : « il n'est
  pas à jour sur où on en est, et ne me dit rien quand je termine »), par des
  **événements métier numérotés** — voir « Le runtime constate, le cerveau
  propose, l'utilisateur décide » ci-dessous. La revue et le rapport ouvrent
  un tour d'analyse : le Control Center fait dire tout de suite l'accusé fixe
  `CALIBRATION_ANALYSIS_ACK` (« Tes résultats viennent d'arriver, je les
  analyse. »), puis ouvre un tour du cerveau en mode calibration
  (`render_calibration_event`, `source: system` — il ne porte donc aucun
  accord) dont la réponse est dite par la voie des relais
  (`ClaudeLocalAgent.publish_notice` → `/api/agent/notices` →
  `announce_notice`). Les deux relais sont **typés** (contrat
  `docs/conversation-events.md`, « Spontaneous notices ») : l'accusé est un
  `ack` transitoire de 15 s (`CALIBRATION_ACK_TTL_S`), l'analyse un `result`,
  et ils partagent `supersedes_key = calibration:<séance>:<révision>` —
  l'analyse remplace l'accusé qui n'a pas encore démarré, et un accusé resté en
  file expire au lieu d'être dit en retard. Une analyse à la fois ; un événement arrivé pendant
  qu'elle tourne attend, et le plus récent remplace l'attente. **Une analyse
  caduque se tait** : si une transition du parcours plus récente
  (`stage_entered`, `review_ready`, `decision_committed`, `report_ready`) est
  arrivée pendant qu'il réfléchissait, sa réponse n'est pas dite
  (`barehands.calibration_analysis_stale`). Codex, qui n'a pas de voie de
  relais, n'analyse rien (`barehands.calibration_event_unsupported`) ; le fil
  des événements lui est joint quand même.
- **Le runtime constate, le cerveau propose, l'utilisateur décide** (retour du
  28/09). Quatre rôles, et aucun ne déborde :

  - **le runtime mesure et constate** — quel exercice tourne, ce qui a réussi
    ou échoué, **pourquoi** (cause déterministe), quelles valeurs sont
    effectives, si une proposition respecte les invariants ;
  - **le cerveau interprète et propose** — il relie le ressenti aux mesures,
    choisit les réglages pertinents et **prépare** des valeurs ; il n'a plus
    de commande « applique » (`calibration_apply_trial` n'existe plus) ;
  - **l'utilisateur décide** — aucune proposition ne touche le moteur avant sa
    validation explicite (bouton du panneau, ou parole vérifiée) ;
  - **l'écran rend tout visible** — le panneau de calibration.

  **Interprétation des résultats.** Chaque ligne de revue porte
  `assessment` ∈ `good`, `warning`, `bad`, `neutral`, calculé par le parcours
  (`assessMetric`, seuils d'**affichage** `REVIEW_ASSESS` : plus bas est
  mieux pour les délais, taux, erreurs ; plus haut pour les réussites ; les
  bandes du C contre les valeurs **effectives**), jamais tiré de la taille du
  nombre ; `neutral` = non mesuré ou sans sens bon/mauvais. L'écran le rend
  par une couleur, une marque (✓ ! ✕ –) **et** un mot (« Bon », « Trop
  élevé »…), dans la revue centrale comme dans le panneau ; l'événement
  `review_ready` les porte au cerveau, qui ne les contredit pas.
  **Cause déterministe** : la phrase d'échec du verdict et, pour le C, les
  critères un par un (`cPoseChecks` : écart pouce-index, repli des trois autres
  doigts, majeur écarté, index déplié, posture tenue). Le repli est **mesuré**
  : la couture publie `foldPalms` (portée des trois autres doigts en paumes,
  `otherFingersReach`), l'étape en range la médiane (`c_pose_fold_palms`,
  métrique du contrat, plus bas = plus replié) et la juge contre la rampe
  effective `pointingFoldStartPalms` → `pointingFoldEndPalms`. Un C refusé
  « doigts trop dépliés » se règle par `wake_too_strict` sur ces deux clés.

  **Événements.** `POST /api/barehands/calibration-event`, corps fermé par
  `parse_calibration_event` (≤ 16 Ko), `revision` entier ≥ 1 **monotone**
  (attribuée par la page, `calibrationEvent`, un seul fil pour le parcours et
  la séance de l'agent), `source` ∈ `ui` (bouton), `voice`, `panel`, `brain` :

  | Type | Émis par | Porte |
  |---|---|---|
  | `stage_entered` | parcours (`enterPhase` INTRO) | étape, libellé, essai n° |
  | `review_ready` | parcours (`enterReview`) | verdict, cause, critères, lignes `{label,text,assessment,word}`, essai en attente ; la page y joint `context` (valeurs enregistrées/effectives des clés de l'étape, historique des décisions, essais, ressentis — `reviewContext`) |
  | `decision_committed` | parcours (`recordDecision` + `flushDecision`) | étape, décision (`validated`, `rerun`, `skipped`, `accepted_unverified`), essai n°, raison, étape d'après (`report` au rapport), source |
  | `proposal_ready` | séance (`prepareTrial`) | `pr-N`, étape, essai n°, phrase, valeurs proposées / effectives / enregistrées |
  | `trial_applied` | séance (`commitProposal`) | `pr-N`, `tr-N`, action, valeurs relues, `verified` |
  | `trial_resolved` / `trial_rolled_back` | séance | l'essai, son verdict / ce qui est défait |
  | `report_ready` | parcours (`conclude`) | rapport, ce qu'« Enregistrer » rangera, réglages gardés |

  **Dans l'ordre des faits** : pendant qu'une décision déplace le parcours, ce
  qu'il annonce (étape suivante, rapport) attend `decision_committed`
  (`heldEvents`). **Une action métier = un événement métier** : bouton, voix
  (`S.command` → `flow.act('voice', …)`) ou panneau produisent les mêmes
  événements, seule `source` change. Le Control Center range les 12 derniers
  (`CalibrationSessionRegistry.record_event`) et joint les 8 derniers, en une
  ligne chacun (`describe_calibration_event`, « r47 · décision : c_pose validé,
  essai n° 3 ; maintenant : pinch_primary (source : ui) »), à **chaque** tour
  du cerveau pendant la séance, avec la révision et la proposition en attente.

  **Proposition, séparée de l'essai.** `calibration_prepare_trial` crée
  `pr-N` (`prepareTrial`) : `pending`, liée à la revue qui l'a vue naître
  (étape, essai n°, état effectif). Une nouvelle la remplace (`superseded`),
  « Écarter » la retire (`discarded`) ; une décision, un nouvel essai de
  l'exercice ou un autre état effectif la **périment** (`stale`) — la valider
  est alors refusé `barehands_calibration_proposal_stale`, rien n'est
  appliqué. L'utilisateur corrige chaque valeur au curseur ou au champ
  (`editProposal`, ramenée au pas et aux bornes de la clé, invariants jugés à
  chaque changement ; « Remettre » = `resetProposalKey`). Ce qui s'applique
  est **ce que l'écran montre**, jamais l'ancien JSON du cerveau.

  **Validation, transactionnelle** (`commitProposal`, un appel, un reçu) :

  - `rerun` : vérifier → appliquer (`applyTrial`, porte interne) → **relire**
    (reçu du moteur **et** couche effective relue, chaque clé égale à la
    valeur demandée) → refaire l'exercice qui juge l'essai (`rerunStage`) →
    `steps: [applied, verified, rerun]`, essai n° suivant ;
  - `continue` : vérifier → appliquer → relire → garder (`trials.accept()`,
    enregistré) → étape soldée `accepted_unverified` (`flow.acceptUnverified`,
    une réussite garde sa mesure, un échec reste un échec) → étape suivante
    → `steps: [applied, verified, saved, advanced]`. L'essai porte
    `basis: user_unverified` ; le rapport dit « réglage accepté par vous · non
    revérifié sur cet exercice », jamais « validé par la calibration ».

  Une relecture fausse défait l'essai (`barehands_calibration_readback_mismatch`)
  sans le compter contre l'hypothèse (verdict `inconclusive`, confiance
  intacte : panne, pas démenti). Un second appel pendant la transaction est
  refusé (`barehands_calibration_commit_busy`) ; une proposition déjà appliquée
  aussi (`barehands_calibration_proposal_committed`). Voix : seulement avec
  l'accord vérifié (`consent.verifiedBy: control_center`), sinon
  `barehands_calibration_consent_missing`.

  **Le panneau de calibration** (`createCalibrationPanel`, monté dans la coque
  à l'ouverture de la séance, fermé avec elle) : flottant à gauche, 372 px,
  son propre défilement, déplaçable par l'en-tête (borné à la fenêtre,
  l'en-tête reste attrapable), repliable en une languette qui dit l'état
  (« C · essai 3 · 2 changements proposés ») ; place et repli retenus
  (`localStorage`, confort seulement). Quatre zones : **État de l'exercice**
  (étape, essai n°, verdict, cause, critères), **Résultats** (valeur +
  interprétation), **Proposition** (phrase du cerveau, « Proposition non
  appliquée », puis par clé *Enregistré* / *Effectif* / *Proposé* avec l'écart,
  un curseur, un champ, « Remettre »), **Actions** (« Appliquer et refaire »,
  « Appliquer et continuer », « Écarter ») et le **reçu** (✓ changements
  appliqués, ✓ valeurs effectives vérifiées, ✓ exercice relancé, essai n°). Il
  ne tient aucun état métier : il relit la séance et le parcours à chaque
  événement.

  **Le cerveau** (`BRIEF_CALIBRATION_MODE`) : comprendre → proposer
  (`calibration_prepare_trial`) → attendre. Il n'annonce une application ou
  une relance qu'après le reçu qui la montre, et il n'enchaîne pas d'appels
  pour compléter une validation : le runtime fait la transaction.

- **La caméra au centre** sur les écrans où l'on place la main (repos, posture
  de réveil : `camera:true` dans `STEPS`) : `deps.cameraView()` rend un
  `<video>` du flux ouvert, en miroir, monté dans la région `exercise` ; la
  démonstration se range alors dans le coin (`jf-demo-aside`). Sans caméra
  ouverte, l'écran reste celui d'avant.
- **Un appui s'entend** : le contrôleur appelle `deps.onPress(canal)` quand un
  contact de pincement passe à `pressed` ; la page joue un « tic » (pouce-index)
  ou un « toc-toc » plus grave (pouce-majeur, clic droit), synthétisés en Web
  Audio. Partout où Bare Hands suit les mains, pas seulement en calibration.
  Chrome tient le contexte audio suspendu tant que la page n'a pas reçu un
  vrai geste (un clic Bare Hands n'en est pas un) : le contexte se crée et se
  reprend au premier `pointerdown`/`keydown`, et un appui pendant qu'il est
  suspendu ne programme **rien** (un son programmé dans un contexte suspendu
  sortait des secondes plus tard) ; la page le dit une fois (toast).
- **Le jeton suit le moteur de clic** (retour du 28/09 : « il donne
  l'impression de cliquer et le clic ne part pas »). `state` et `progress` des
  jetons (pointillé, plein, anneau) viennent du canal primaire du moteur
  d'intention (`semantics.pinch.contacts`, qui porte désormais `progress`),
  plus du détecteur hérité du suivi, qui lisait le rapport brut sans confiance
  de canal, sans rejet du poing ni seuils calibrés.
- **Garder le viseur n'est pas le faire apparaître** (retour du 28/09 : « le
  viseur part dès que la main est un tout petit peu relâchée »). Une main qui
  pointe se maintient sur `pointingPostureScore(…, hold=true)` : repli plein
  jusqu'à `pointingFoldEndPalms`, nul 0,2 paume plus loin
  (`POINTING_HOLD_FOLD_SLACK_PALMS`), et portée d'index pleine dès
  `wakeIndexMin`, nulle à 0,8 × `wakeIndexMin`
  (`POINTING_HOLD_INDEX_FACTOR`). L'entrée et le réveil gardent le repli
  strict ; une main à plat (≈ 1,8 paume) ou un poing retirent toujours le
  viseur.
- **Outils toujours déclarés, refusés hors séance.** Dix outils
  `calibration_*` sur `jarvis-barehands` (table ci-dessous). Hors séance, le
  Control Center refuse `barehands_calibration_inactive` (409) **avant toute
  attente** ; la page refuse de même si elle n'a pas de séance (défense en
  profondeur). Métadonnées dans `mcp_tool_meta.BAREHANDS`, sorties typées
  `mcp_results.Calibration*Result`, catalogue et inspecteur sans code de plus.

| Outil (= commande) | Ce qu'il fait | Arguments (fermés) |
|---|---|---|
| `calibration_status` | exercice à l'écran, valeurs effectives / enregistrées / d'essai, 24 dernières lignes de mesures (avec l'essai sous lequel chacune a été prise), retours, preuves, hypothèses, essais | — |
| `calibration_record_feedback` | range un retour `createUserFeedback` (source `voice`), rend les causes suggérées (`FEEDBACK_CAUSES`) | `categories` (1-3, vocabulaire), `text` (mot pour mot, ≤ 500) |
| `calibration_propose_hypothesis` | ouvre une hypothèse ; chaque preuve est **valorisée par le code** (`aggregateMetric`) | `cause`, `confidence` (plafonnée à 0,8), `evidence[{metric, aggregate, source_refs}]`, `feedback_refs` |
| `calibration_prepare_trial` | **prépare** une proposition visible dans le panneau, **rien n'est appliqué** ; mêmes règles qu'un essai (cause, canal, un essai non jugé à la fois) et invariants jugés à sec ; seulement sur une revue | `hypothesis_ref`, `patch` (1-8 clés d'essai), `summary` (≤ 300, mots d'utilisateur), `untouched` (facultatif) |
| `calibration_commit_proposal` | **valide** la proposition au nom de l'utilisateur : transaction de la page (appliquer → relire le moteur → refaire l'exercice, ou garder « non revérifié » et avancer) ; accord vérifié par le Control Center | `proposal_ref`, `action` (`rerun`/`continue`), `user_quote` |
| `calibration_resolve_trial` | `resolveTrialOutcome` + règle de confiance | `trial_ref`, `verdict`, `comparisons`, `before_refs`, `after_refs`, `feedback_refs` |
| `calibration_rollback_trial` | défait le dernier essai, valeurs d'avant relues | — |
| `calibration_accept_trial` | range l'essai — **seule** persistance | `user_quote` |
| `calibration_rerun_exercise` | refait l'exercice joué (ou en cours) | — |
| `calibration_next_exercise` | passe à l'exercice suivant | — |

**Rétention (décision 41, précisée).** Les formes de séance restent dans la
page. Ce qui en sort vers le cerveau — lignes de mesures scalaires, retours
avec leur texte, hypothèses, essais — ne sort que **dans un reçu**, à sa
demande, pendant la séance : le Control Center le valide et le relaie, ne le
range nulle part et **la calibration** ne le journalise pas (ses lignes ne
portent que des noms de commande, des codes et des identifiants courts).
**Mais le journal général du cerveau**, comme pour chaque tour, écrit la phrase
de l'utilisateur (`agent.input`) et les événements du CLI, résultats d'outils
`calibration_*` compris (`agent.event`) : la question de leur rétention est
posée à l'Humain (Issue ISSUE-03 de la tâche), le journal général n'est pas
changé ici.

Refus nommés de la séance (dans `result.errors`, sous `barehands_calibration_refused`) :
`barehands_calibration_hypothesis_duplicate`, `_hypothesis_disproven`,
`_trial_off_hypothesis`, `_trial_unresolved`, `_trial_unknown`,
`_trial_resolved`, `_trial_unmeasured`, `_refs_misplaced`, `_consent_missing`,
`_exercise_unavailable`, plus ceux du contrat (`barehands_feedback_*`,
`barehands_evidence_*`, `barehands_measurement_missing`,
`barehands_trial_*`) et du gestionnaire d'essai (décision 48).

### Décision 51 — le mode calibration, par tour

Le drapeau est joint **par le Control Center** (`agent_ask`), pas par Core,
contrairement au mode présentation : c'est la page qui déclare la séance au
Control Center, et le faire transiter par Core ajouterait un aller-retour et un
second propriétaire. Pendant une séance, le contexte du tour reçoit
`calibration: {active, exercise, trial}` ; hors séance il est **identique**
à avant. `build_agent_brief` y appose `BRIEF_CALIBRATION_MODE`
(`control_center.py`, déclarée au registre de consignes sous
`backend.turn.calibration_mode`) et une ligne « Séance : exercice à l'écran :
… ; essai en cours : … ». La consigne dit au cerveau qu'il est l'assistant de
calibration ; que les nombres viennent de `calibration_status` et de lui seul,
cités par référence ; qu'un ressenti se note mot pour mot ; qu'une cause est
une hypothèse, modeste ; qu'un essai se juge après avoir refait l'exercice et
qu'un essai sans amélioration ne se refait pas sans preuve nouvelle ; qu'un
« annule » s'exécute tout de suite, se note comme retour et laisse l'essai à
juger ; que chaque tour fait lui-même ses appels courts `calibration_*`, **sans
jamais confier la calibration à un sous-agent d'arrière-plan** (la règle de
délégation du cerveau l'y enverrait sinon) ; qu'il ne
règle rien par `settings_set barehands.*` pendant la séance et ne range qu'à la
demande explicite, en recopiant les mots de l'utilisateur ; qu'il n'annonce que
ce que le reçu montre ; qu'il répond à voix en une ou deux phrases courtes, sans
jargon. La consigne système Bare Hands (`BRAIN_BAREHANDS_PROMPT`) dit seulement
que ces outils n'existent que pendant une séance.

**La voix** : en `continuous_brain` la surface vocale n'a aucun outil
(décision 34 de la voix) ; une phrase dite pendant la séance devient un tour
Core → `ControlCenterBrainBackend` → `POST /api/agent/ask` → mode calibration.
Rien de nouveau dans la couche vocale : elle relaie la réponse du cerveau
comme toute autre, et la consigne du tour la veut courte.

### Décision 52 — le code chiffre, l'agent désigne ; un démenti compte

- **Aucun nombre de l'agent n'entre dans une preuve.** Le schéma de charge
  utile (`jarvis/domain/barehands_calibration.py`) est fermé : `value`,
  `values`, `delta`, `before`, `after` sont des clés inconnues, refusées avant
  la page ; la page ne recopie que `metric`, `aggregate`, `sourceRefs`, et
  `createEvidence` refuserait de toute façon une valeur embarquée. La valeur
  d'une preuve est **calculée** (`aggregateMetric` sur le jeu de mesures de la
  séance) et rendue.
- **Avant et après se prouvent par le parcours, par état effectif.** Chaque
  ligne du jeu de mesures porte l'essai et l'**état effectif** sous lesquels
  elle a été prise (`session().rowMeta` : `{stage, exerciseRef, trialRef,
  stateId, at}` ; la page passe `deps.trialRef` et `deps.stateRef` au
  parcours). La séance numérote l'état : chaque essai appliqué en ouvre un
  neuf, un retour arrière rend celui d'avant l'essai défait, une acceptation
  **garde** le sien (l'effectif ne change pas, il devient l'enregistré). Un
  essai note `baseStateId` (l'état sur lequel il a été appliqué) et `stateId`.
  `resolve` refuse une mesure « après » qui n'a pas été prise sous `stateId` et
  une mesure « avant » qui n'a pas été prise sous `baseStateId`
  (`barehands_calibration_refs_misplaced`) — ainsi, après un essai gardé, le
  suivant se compare aux mesures prises sous le réglage gardé, jamais à celles
  d'avant (reprise QA réelle, round 5 : les deltas recomptaient un gain déjà
  gardé).
- **L'avis seul compte, mais pas comme une mesure** (round 6) : un
  « improved » soutenu par le ressenti noté de l'utilisateur **sans** delta
  mesuré dans ce sens (pas de mesures d'avant sous l'état courant, ou aucune
  mesure après) rapproche la confiance de 0,7 de moitié (`feelingCeiling`,
  `feelingGain` ; jamais au-delà, jamais à la baisse) et ne rend **jamais**
  l'hypothèse « supported ». Le reçu et la ligne de l'écran disent sur quoi le
  verdict repose (`basis` : `measured`, `feeling`, `none` ; « Essai jugé sur
  votre ressenti, sans mesure »). Bouton et voix partagent la règle.
- **Assez de mesures pour un verdict chiffré** : « improved », « worse » ou
  « no_change » appuyés sur des comparaisons exigent au moins **trois** épisodes après
  l'essai (`MIN_AFTER_EPISODES`, le minimum de la calibration elle-même) ou une
  ligne d'exercice entière (`ex-N`, `ng-N`) ; sinon
  `barehands_calibration_too_few_measures` — l'avis noté de l'utilisateur ou
  « inconclusive » restent possibles.
- **L'issue passe par `resolveTrialOutcome`** avec l'instant d'application de
  l'essai (ms de séance) et les **enregistrements** des retours cités : un
  « mieux » contredit par les deltas ou par la parole se refuse.
- **La confiance ne bouge que par une issue résolue**, par une règle fixe
  (`CONFIDENCE_RULE`) : `improved` → c + (0,95 − c) × 0,5 (et `supported` si
  l'hypothèse a une preuve mesurée) ; `no_change` → c × 0,6 ; `worse` → c × 0,4 ;
  `weakened`, ou `rejected` sous 0,15 ; `inconclusive` → c × 0,8
  (`inconclusiveFactor`), mesuré ou non : **aucun verdict ne laisse la
  confiance intacte après un essai, sauf `improved`**. Seule l'hypothèse
  testée par l'essai bouge.
- **Annulé n'est pas jugé** (reprise QA : appliquer puis annuler en boucle
  gardait l'hypothèse à 0,8, ouverte). `calibration_rollback_trial` reste
  immédiat — l'utilisateur dit « annule », ça s'annule —, mais l'essai annulé
  reste **à juger** et bloque le suivant (`_trial_unresolved`, qui le dit). Il
  se juge sur les lignes prises **pendant** qu'il était appliqué ; s'il n'y en a
  aucune, « no_change » est refusé (`barehands_calibration_trial_unmeasured`) ;
  « improved » et « worse » ne passent que soutenus par l'avis noté de
  l'utilisateur (règle de `resolveTrialOutcome`) ; « inconclusive » coûte × 0,8.
- **Garder exige un essai jugé, et pas « worse »** (round 4 : un essai jamais
  mesuré a été gardé) : `barehands_calibration_trial_unresolved`,
  `barehands_calibration_trial_worse`. À l'écran, « Garder ce réglage » est un
  avis : il range un retour `fine` et juge chaque essai non jugé « improved ».
  **S'il y a des mesures sous l'essai sur son exercice**, le jugement porte les
  comparaisons sur les métriques de la preuve (avant = état de base, après =
  état de l'essai, même code qu'au jugement vocal) et le contrat refuse un
  « mieux » démenti ; l'écran dit « Les mesures disent le contraire — refaites
  l'exercice ou annulez l'essai. » (round 5 : un essai mesurablement pire avait
  été gardé). L'avis seul ne suffit que sans mesure sous l'essai. Le bouton « Annuler
  l'essai » range aussi un retour (`unclear`, « Annuler l'essai (bouton) ») ; la
  voix note ce que l'utilisateur a dit.
- **Un essai se juge sur son exercice** (reprise QA réelle, round 4 : « refais »
  rejouait la visée pour une hypothèse de relâchement, quatre essais jamais
  mesurés). Chaque essai porte ses **exercices** (`exercises`) : ceux qui
  mesurent sa cause (`CAUSE_EXERCISES`, table fermée de la séance), restreints
  au canal des clés propres à un canal (`pressRatio`/`releaseRatio` →
  `pinch_primary`, `secondary*` → `pinch_secondary`), sinon aux exercices de la
  preuve. Un essai dont une clé règle l'autre canal que sa preuve se refuse
  (`barehands_calibration_trial_channel_mismatch`). Au jugement, avant et après
  viennent de ses exercices (`_refs_off_exercise`) et du **même** exercice des
  deux côtés (`_refs_mismatched`), et une comparaison porte sur une métrique de
  la preuve de l'hypothèse quand elle en a une (`_comparison_off_evidence`).
- **Un démenti ne se répète pas** : une hypothèse `weakened`/`rejected` ne
  s'essaie plus (`_hypothesis_disproven`) ; la même cause ne se repropose
  qu'avec au moins une preuve (ligne de mesures) ou un retour **postérieur** au
  démenti ; une cause déjà ouverte ne se duplique pas. Un essai ne touche que les
  clés de sa cause (`HYPOTHESIS_CAUSE_KEYS`) et un seul essai non jugé existe à
  la fois — sans quoi l'issue ne dirait pas lequel a compté.

### Décision 53 — rien ne se range sans l'utilisateur, et le code le vérifie

`calibration_accept_trial` prend `user_quote` : les mots de l'utilisateur. Le
Control Center garde, **pendant la séance seulement et en mémoire seulement**,
les 12 dernières phrases reçues par `/api/agent/ask` qui sont **adressées**
(`addressing: addressed`, la valeur par défaut d'un tour sans contexte) et
**dites par l'utilisateur** — ni un tour `uncertain` ou `ambient` (télévision,
tiers), ni un tour que Core ouvre lui-même (`source: system`, le réveil de
travail de fond ; `_turn_context` le marque, et seulement lui) —, et l'instant où
le dernier essai a été appliqué (reçu `applied` de `calibration_commit_proposal`
avec `action: rerun`, ou battement qui porte l'essai, décision 50).
`calibration_commit_proposal` suit la même règle, sur sa propre fenêtre : les
phrases dites **depuis que la proposition a été préparée** (reçu de
`calibration_prepare_trial`), et des mots qui acceptent une proposition
(`COMMIT_WORDS` : ceux de garder, plus « applique », « essaie », « refais »,
« relance », « continue », « vas-y »…) ; la page reçoit
`{proposalRef, action, consent:{source:'voice', quote, verifiedBy:'control_center'}}`.

**Une citation n'est pas un accord** (reprise QA, deux passes : « le garde »
se trouvait dans « non, ne le garde surtout pas », puis « nan, on garde
l'ancien » passait et « Bon. Oui, garde-le, c'est mieux ! » était refusé).
`consent_found` (`jarvis/domain/barehands_calibration.py`), dans une phrase dite
**après** l'essai :

1. neutralise d'abord les **tournures positives** qui contiennent une négation
   (`POSITIVE_IDIOMS`, liste fermée : « rien à redire », « pas mal », « ne
   colle plus », « ne saute plus », « plus de clics fantômes », « pas de
   souci »…) ;
2. refuse la phrase entière si elle porte **un marqueur de refus, de doute, de
   retour en arrière, d'indifférence ou de plaisanterie** (`REFUSAL_MARKERS` :
   non, nan, no, ne/n', pas, jamais, rien, nul, annule, retire, enlève, remets,
   reviens, stop, oublie, ancien, autre, pire, bof, moyen, pareil, attends,
   hésite, doute, hmm, euh, rigole, plaisante, fiche… ; `REFUSAL_PHRASES` :
   « peut-être », « laisse tomber », « comme avant », « mieux avant », « moins
   bien », « si tu veux », « comme tu veux », « je sais pas », « on verra »), ou
   une **question** (« ? ») ;
3. exige que la citation soit une **suite de propositions entières** de la
   phrase (coupées à la ponctuation et aux coordinations `CLAUSE_BREAKERS` :
   mais, et, sauf, ou, puis…, « par contre », « en revanche ») — « oui » dans
   « oui c'est bien mieux » est un morceau, « Oui, garde-le » dans « Bon. Oui,
   garde-le, c'est mieux ! » est une suite entière ;
4. exige un **mot de garde** dans la citation (`KEEP_WORDS` : garde/garder/
   gardons…, conserve, oui, ouais, ok, d'accord, valide, enregistre, adopte,
   parfait, nickel ; `KEEP_PHRASES` : « c'est bon », « vas-y », « allez-y ») —
   « c'est mieux », « c'est pareil », « ça colle toujours » constatent sans
   demander.

**Limites, dites** : listes fermées et françaises ; une ironie sans marqueur
passe ; « c'est mieux qu'avant, garde-le » passe (seuls « comme avant »,
« mieux avant » et « l'ancien » refusent) ; une tournure positive absente de
`POSITIVE_IDIOMS` qui contient une négation (« ça ne bégaie plus ») fait
refuser. Le tableau des deux sens (accords qui doivent passer, faux accords qui
ne doivent jamais passer) est un test paramétré.

Casse, ponctuation et blancs sont ignorés. Les listes refusent trop plutôt que
pas assez : un accord manqué se redemande en une phrase (la consigne le dit),
un faux accord range un réglage. Sinon `barehands_calibration_consent_missing`
(409) avec le motif (phrase qui doute, morceau de proposition, rien dit depuis
l'essai), et rien ne part vers la page. Trouvée, la charge utile est
**remplacée** par l'accord que la page lit
(`{consent:{source:'voice', quote, verifiedBy:'control_center'}}`) : le cerveau
n'écrit jamais `verifiedBy`. La page refuse un accord vocal sans cette marque ;
à l'écran, l'accord est le bouton « Garder ce réglage » lui-même. Chaque accord
se range dans la séance (`consents()`) ; après l'acceptation, la fenêtre est
fermée (plus d'essai : un second « garder » est refusé). Les phrases gardées pour
l'accord s'effacent à la fin de la séance et **ce module** ne les journalise pas
(ses lignes ne portent que leur nombre) ; le journal général du cerveau les porte
comme tout tour (`agent.input`, ISSUE-03).

Ce que la vérification **ne** prouve pas : qu'une phrase sans doute voulait dire
« garde ça ». Elle prouve que l'utilisateur a dit, depuis l'essai, une
proposition d'accord que le cerveau cite telle quelle ; le reste est à la
consigne, et la QA (trace réelle) le regarde.

**Modèle de menace.** Ces vérifications défendent contre un cerveau qui
**comprend mal** l'utilisateur, pas contre un cerveau hostile : le cerveau est
de confiance pour appeler ses outils, et ses propres moyens (Bash, sous-agents,
requêtes locales) sont hors du modèle — il pourrait poster lui-même sur la
boucle locale. Comme le canal de la Slice 12, la route de séance et
`/api/agent/ask` acceptent une requête **sans** `Origin` (processus locaux :
serveurs MCP, Core) ; une origine étrangère est refusée. Un appel direct de la
surface de la page (`JarvisBarehands.calibrationAgent.acceptTrial` avec
`verifiedBy` forgé, depuis la console du navigateur) est aussi hors du modèle :
c'est l'utilisateur lui-même, à son clavier.

### Décision 54 — le transport étendu, sans rien relâcher

Le canal de la Slice 12 (§ 12) porte les commandes de calibration avec **deux
ajouts bornés** et rien d'autre :

- **charge utile** (`payload`), seulement pour une commande de calibration,
  validée par un schéma fermé par commande avant d'être mise en file
  (`parse_command_request`) ; demande ≤ 4 Ko (`MAX_CALIBRATION_REQUEST_BYTES`),
  les commandes de cycle de vie gardant leur borne de 1 Ko et leur refus d'un
  champ de plus ;
- **résultat structuré** (`result`) dans le reçu, fermé par commande
  (`parse_command_receipt`, schémas imbriqués compris), ≤ 16 Ko
  (`MAX_CALIBRATION_RECEIPT_BYTES`) — la route lit la commande attendue
  (`broker.expected`) avant le corps, donc un reçu de cycle de vie reste borné à
  1 Ko et refuse `result`. Un refus porte un code de tête fermé
  (`CALIBRATION_PAGE_CODES` : `barehands_calibration_inactive`,
  `barehands_calibration_refused`, `barehands_flow_absent`,
  `barehands_command_unknown`) et ses fautes précises dans `result.errors`
  (`barehands_[a-z0-9_]+`, 8 au plus, 200 caractères chacune), que l'outil MCP
  recopie dans son erreur.

**Un reçu refusé solde la commande, nommé** (reprise QA). Un reçu mal formé,
trop gros ou illisible (y compris un JSON imbriqué à l'extrême) était refusé à la
page (400/413) et la commande **échouait à son échéance** : le cerveau lisait
« issue inconnue » alors que la page avait peut-être appliqué ou gardé un
essai. La route solde maintenant la commande attendue (`broker.fail`) avec
`barehands_receipt_invalid` ou `barehands_receipt_too_large` (502), dont la
phrase dit que la page a répondu, a **peut-être agi**, et qu'il faut relire
(`calibration_status`) avant toute autre chose. Vaut pour toute commande, cycle
de vie compris ; journal `barehands.receipt_rejected`.

**`calibration_status` tient dans son reçu** : nombres arrondis à trois
décimales, budget de 14 000 octets UTF-8 pour le `result` ; au-delà, les plus
anciennes lignes partent par passes à planchers (retours, preuves, essais, puis
mesures ; jamais les hypothèses) et `truncated` compte ce qui est parti par
famille.

Inchangés : échéance 3 s, une commande en vol, remise exclusive, identifiant à
usage unique, journal par identifiant court. Les reçus de calibration ne
passent pas par `voice.record` (le nom brut d'un outil n'a rien à dire à
l'écran) : la séance écrit sa propre ligne, en mots d'utilisateur.

**`settings_set` pendant une séance** (READINESS D3) : refusé avec
`barehands_calibration_active` pour **tous** les réglages Bare Hands qui
changent ce que fait le moteur — `assistance`, `sensitivity`, `target_preview`,
`sleep_timeout_ms`, `tool` (`settings_mcp.CALIBRATION_GUARDED_OPTIONS`, qui lit
la route de séance). Restent libres l'interrupteur (`enabled` : éteindre doit
toujours marcher, et ferme la séance), la lecture de diagnostic, la proposition
de calibration et le champ de compatibilité du tutoriel. Hors séance, rien ne
change. L'écran de la page, lui, écrit ses réglages par sa propre route, comme
avant.

**`JarvisBarehands.trial` hors séance** (report de la décision 48) :
`apply`, `rollback` et `accept` refusent `barehands_calibration_inactive` hors
calibration ; `status`, `history` et `discard` restent libres. L'exemption
`{source:'ui'}` de la première version n'avait **aucun** appelant de production
(les commandes de repli passent par la séance de l'agent) : elle est retirée. Le
gestionnaire sans porte reste lisible pour le diagnostic et les tests, comme les
autres instances vivantes, sous `JarvisBarehands.adapters.trials`.

### Décision 55 — les commandes de repli à l'écran, et refaire / passer

Pour qui ne parle pas, la coque porte sous la ligne de commentaire un groupe
`data-calibration-coach` (`createCoachPanel`) : quatre ressentis du vocabulaire
fermé — « Le relâchement colle » (`release_sticky`), « Clics fantômes »
(`false_click`), « Difficile de viser » (`hard_to_aim`), « C'est bien »
(`fine`) — et, **seulement quand un essai est en cours**, « Annuler l'essai » /
« Garder ce réglage ». Mêmes portes que la voix (`recordFeedback` source `ui`,
`rollbackTrial`, `acceptTrial` avec le bouton pour accord) ; une ligne vivante
(`aria-live`) dit le résultat ou le refus, les boutons sont rendus dans un
`finally`. Ce que fait la voix s'y écrit aussi (« Réglage d'essai appliqué —
rien n'est encore enregistré »). La revue d'exercice complète reste la Slice 07.

Le parcours gagne deux portes : `rerun(étape?)` refait l'exercice **nommé**
(liste fermée `STAGE`), ou sans nom l'exercice **joué** (celui qu'on joue s'il
n'est pas soldé, sinon le dernier soldé), et `next()` passe à l'exercice suivant
(en soldant « passé » l'exercice en cours). Toutes deux refusent au
récapitulatif (`concluded()`). `calibration_rerun_exercise` prend un `exercise`
facultatif ; absent, c'est l'exercice de l'essai non jugé en cours.

**Le verdict se tient tant qu'un essai attend sa mesure** (pris en avance sur
la Slice 07) : après le verdict d'un exercice qui juge un essai appliqué et non
jugé (`deps.holdAfterResult`), le parcours **n'avance pas** — la coque le dit
et offre « Refaire l'exercice », « Continuer », « Quitter ». La revue complète
reste la Slice 07.

**Le reçu de `calibration_status` ne répète plus les tables entières** : les
valeurs effectives et enregistrées ne portent que les clés qui s'écartent du
défaut du contrat… **remplacé au round 6** : les deux tables portent **toutes**
les clés d'essai annoncées, arrondies à trois décimales, dès le premier appel
(≈ 2 Ko, dans le budget du reçu) — le cerveau n'a jamais à chercher une valeur
ailleurs, et la consigne lui interdit `settings_get`/`settings_set` et toute
lecture de fichier ou de code (Read, Grep, Bash) pendant la séance ; l'essai, en entier.
Les lignes de mesures et d'essais portent leur état effectif (`stateId`,
`baseStateId`).

**L'écran parle à l'utilisateur** : les refus s'affichent en français
d'utilisateur (`USER_TEXT` de la séance : « Ce réglage a été jugé moins bon :
il ne se garde pas. Annulez-le. »…), sans référence ni mot de vocabulaire ; le
message précis part au cerveau et au journal. Annuler un essai déjà jugé ne
dit pas qu'il « reste à juger ».

**Un réglage gardé n'est pas une calibration** (round 4) : un profil qui ne
porte que des valeurs acceptées (`tuning`) a `tuned: true` et
`calibrated: false` ; `calibrated` ne se dit que d'une mesure de la main (JS et
Python, dérivé à la lecture : aucune migration à écrire). L'onglet le dit
(« Aucune mesure de votre main, mais des réglages gardés »), et « Effacer le
profil » reste possible.

**Le tour de calibration n'est pas un tour à déléguer** : les appels
`calibration_*` ne comptent pas dans `agent.turn_over_budget` (inline), comme
les outils d'affichage (`claude_local.CALIBRATION_TOOLS`), et un tour **envoyé
avec la consigne du mode calibration** n'est pas mesuré du tout (round 5 : la
durée seule le signalait) — `ask` reconnaît la consigne
(`CALIBRATION_TURN_MARKER`, parité testée) et la mesure du résultat l'ignore.

**Trace réelle.** Les fixtures `tests/fixtures/barehands_calibration_traces/`
(`falsified.json`, `ambiguous.json`) décrivent les deux conduites que la QA
doit retrouver dans une trace du vrai cerveau, et sont rejouées sous node
contre la vraie séance (`test_barehands_calibration_agent_js.py`). La marche à
suivre pour la trace réelle est dans `docs/OPERATIONS.md` (« Agent de
calibration »).

### Décision 56 — mesurer, revoir, ajuster, refaire : la revue d'exercice

Slice 07 (adaptative). Après la mesure, le parcours **s'arrête** : la phase
`RESULT`, tenue `resultMs` puis suivie d'un passage automatique à l'étape
suivante, est remplacée par une phase `REVIEW` qui **n'avance jamais seule** —
ni le temps, ni le chien de garde, ni une image n'en sortent, dans aucun
exercice, qu'un essai soit en cours ou non. Machine d'une étape :

```
INTRO ──introMs──▶ ARMED ──engagement──▶ RUNNING ──verdict──▶ REVIEW
  ▲                                          │                  │
  │                         Passer (raison) ─┘                  ├─ Valider l'étape ─▶ étape suivante
  │                                                             ├─ Passer (raison) ─▶ étape suivante
  └──────────────────────────── Refaire ◀───────────────────────┤
                                                                ├─ Ajuster (reste en REVIEW)
                                                                └─ Quitter ─▶ parcours fermé
```

`PHASE` vaut `{INTRO, ARMED, RUNNING, REVIEW}` ; le bandeau de phases gagne la
pastille « Revue ». `resultMs` ne règle plus que la tenue de la phrase du
verdict et du vert qui l'accompagne.

**Ce que la revue montre** (région `feedback`, `section.jf-review`) : la phrase
du verdict, « Ce qui a été mesuré » (« essai n° N » dès la deuxième
tentative), des lignes libellé / valeur en français, l'explication de
l'assistant s'il en a une, et — si un essai attend sa mesure sur cet exercice —
une ligne qui le dit (« Refaire » devient alors l'action principale). **Chaque
nombre vient du jeu de mesures de la séance** : une ligne est une métrique du
contrat (`CALIBRATION_METRIC`) résumée par `aggregateMetric` sur les
références de la tentative (`attemptRefs` de la séance) ; elle porte
`data-metric`, `data-aggregate`, `data-refs`, `data-value`, et un test la
recalcule. Table `REVIEW_LINES` du parcours :

| Étape | Lignes (métrique · source) |
|---|---|
| `neutral` | tremblement de la main immobile (`pointer_jitter_px` · ligne `ex-N`) |
| `pinch_primary`, `pinch_secondary` | pincements mesurés (`episode_duration_ms` compté · épisodes), appui et relâchement reconnus (`press_latency_ms`, `release_latency_ms` médianes · épisodes), pincements et relâchements non reconnus (`missed_press_rate`, `missed_release_rate` · `ex-N`, écrite seulement sur `pinchEpisodesMin` épisodes au moins) |
| `hold_release` | pincements tenus mesurés, relâchements trop tôt (`premature_drop_count`), relâchements qui collent (`missed_release_rate`), relâchement reconnu (`release_latency_ms`) |
| `aim` (banc de sélection) | mauvaise étoile, pincements dans le vide, bascules entre voisines, temps d'acquisition médian |
| `drop` | dépôts réussis (`drag_success_rate`), écart au centre (`placement_error_px`), lâchers avant la destination (`premature_drop_count`) |
| `natural_motion`, `aim_no_click` | les taux par minute que le temps surveille |
| `c_pose`, `drag`, `resize` | aucune métrique : le geste lui-même est le verdict |

Aucun nom de paramètre à l'écran ; unités lues sur le contrat (ms, px, %,
« par minute »).

**Les cinq actions**, mêmes portes pour le bouton et la voix :

| Action | Porte du parcours | Voix | Effet |
|---|---|---|---|
| Refaire | `rerun(étape?)` | `calibration_rerun_exercise` | l'étape repart de sa lecture ; `resetStage` efface ce qui se **dérive** de la tentative d'avant (verdict, notes, seuils `pressRatio`… / `jitterPx`, courses de clic ou de glissement) mais **pas l'historique** : épisodes et lignes d'avant restent sous leurs références, c'est la preuve « avant » de l'assistant. Refaire une étape déjà franchie est un **détour** : après l'avoir validée ou passée, le parcours revient où il en était |
| Ajuster | `adjust()` → `deps.adjust(étape)`, offert seulement si `deps.canAdjust()` (une séance d'agent est ouverte) | `calibration_record_feedback` | ouvre les ressentis de la séance de l'agent (« Qu'est-ce qui ne va pas ? ») ; la revue reste — un ressenti mène à une hypothèse, un essai, puis Refaire |
| Valider l'étape | `validate()` | `calibration_next_exercise` **sans** `reason` | seulement depuis une revue **non ratée** (« Continuer » pour une étape que le système a passée) |
| Passer | `chooseSkip()` puis `skip(raison)` | `calibration_next_exercise` **avec** `reason` | décision 57 — même sur une revue réussie : la mesure n'est pas gardée |
| Quitter | `exit()` | — | décision 59 |

`next(raison?)` est la porte de la voix : **avec une raison, elle passe**,
toujours (reprise QA : « passe » à la voix validait une revue réussie et gardait
sa mesure, là où le bouton la passait) ; sans raison, une revue non ratée se
valide et tout le reste exige la raison. Elle rend `{ok, step, code, decision}`
(`validated` | `skipped`) ; la séance de l'agent (`continueFlow`) en fait un
reçu `{exercise, decision}` (schéma fermé du domaine,
`mcp_results.CalibrationNextResult`) ou un refus nommé, et la consigne dit au
cerveau d'annoncer la décision du reçu, jamais une autre. Tant qu'un essai
attend sa mesure sur l'exercice à l'écran, `calibration_next_exercise` est
refusé `barehands_calibration_trial_pending` (refaire, juger ou défaire
d'abord) — **et, depuis la Slice 10, les boutons aussi** : « Valider l'étape »,
« Passer… » (le choix de la raison ne s'ouvre pas), `skip()` et `next()` du
parcours refusent avec le même code et disent à l'écran « Un réglage d'essai
attend d'être jugé sur cet exercice : refaites-le, ou annulez l'essai. »
(`calibration.trial_pending_refused` au journal). Une seule porte, celle du
parcours (`holdAfterResult` de la séance de l'agent) ; un essai qui attend sur
**un autre** exercice ne bloque pas celui-ci. Refaire ne saute pas en avant : une étape jamais jouée placée après
l'endroit où l'on en est se refuse (`canRerun`,
`barehands_calibration_exercise_not_played`) — sinon les étapes
intermédiaires resteraient sans revue ni raison. Une seule machine d'états :
la séance de l'agent n'en a pas, elle appelle celle du parcours.

**Une étape ratée ne se valide pas et ne persiste rien** : sa revue offre
Refaire, Ajuster, Passer, Quitter ; ses clés restent nulles (décision 31), et
une nouvelle tentative ratée efface les seuils d'une tentative réussie d'avant.

Chaque décision se range dans la séance (`session().reviews` :
`{stage, decision: validated|rerun|skipped, status, reason, attempt, t}`) et
dans l'historique (`stage_review`, `stage_validated`, `stage_rerun`,
`stage_skipped`, ajoutés à `SESSION_EVENT`) ; `calibration_status` rend les
douze dernières (`reviews`, schéma fermé du domaine Python).

**Les exercices** (neuf écrans, onze étapes mesurées, dans l'ordre du
parcours — qui **est** l'ordre de `STAGE`, une seule liste) :

| Écran | Étape(s) | Compétence |
|---|---|---|
| 1 | `neutral` | suivi et stabilité au repos |
| 2 | `c_pose` | posture de visée / réveil |
| 3 | `pinch_primary` | pincement primaire |
| 4 | `hold_release` | **tenir puis relâcher** (nouveau) |
| 5 | `pinch_secondary` | pincement secondaire |
| 6 | `aim` | visée (banc de sélection : étoiles petites, voisines, groupe, mobile) |
| 7 | `drag` · `resize` · `drop` | clic contre glissement, manipulation, **dépôt dans une destination** (6C, nouveau) |
| 8 | `natural_motion` · `aim_no_click` | mouvement négatif, visée sans clic |
| 9 | rapport | décision 59 |

Pourquoi cet ordre : du geste le plus simple au plus composé, puis ce qui n'est
pas un geste. La tenue vient **juste après** le pincement primaire (même
doigt, geste tout juste appris) ; le dépôt clôt la fenêtre (il réutilise la
prise de 6A) ; les négatifs restent derniers (décision 47). Un profil range
ses étapes par nom : insérer `hold_release` et `drop` à leur place ne change la
lecture d'aucun profil, et un profil v3 enregistré avant elles les relit
`skipped` (JS `normalizeProfile`, Python `barehands_profile._load_stage`).

**Tenir puis relâcher** (`hold_release`) : trois pincements (`holdRepeats`)
dont la phase fermée tient `holdPinchMs` (800 ms), armés comme un pincement
(creux confirmé), comptés par le segmenteur (`countHeldEpisodes` ; l'écran dit
« Tenez plus longtemps » quand le dernier a été relâché trop tôt). Les
épisodes tenus sont rejoués contre le **vrai** canal : un contact qui finit
avant que la main commence à se rouvrir, ou qui est repris dans le même geste,
est un relâchement **prématuré** (`episode.premature`, lu sur `contact.end` que
`replayPinchContacts` rend désormais — un contact **annulé** doigts fermés est
prématuré) ; un contact appuyé, non prématuré, qui ne lâche pas à la
réouverture est **collé** ; les autres sont **nets**. Les trois catégories
sont exclusives. Ligne `ex-N` : `premature_drop_count`, `missed_release_rate`
(collés / appuyés), `missed_press_rate`, `release_latency_ms` (médiane des
**nets** seulement : un prématuré n'y verse jamais de valeur négative). Aucune clé de profil : c'est de la preuve.
Échéance : ce qui a été tenu est rendu ; rien de tenu → `TOO_FEW_SAMPLES`.

**Déposer** (6C, `drop`) : la même vraie fenêtre, une destination en pointillé
(`div.jf-drop`, taille de la fenêtre) posée à la fin de la lecture de l'autre
côté de l'écran, à la même hauteur. Le banc gagne une porte **facultative**
`rect()` (pixels de la fenêtre, même conversion `toScreen` que le dessin) ;
sans elle, 6C est passée avant sa lecture (`SCENE_UNAVAILABLE`), sans
destination inventée. Un relâchement dont le centre tombe à `dropTolerancePx`
(48 px) par axe réussit ; sinon c'est un lâcher avant la destination, dit à
l'écran (« Relâchée à N px du centre »), jusqu'à `dropAttemptsMax` (3). Ligne
`ex-N` : `drag_success_rate`, `placement_error_px`, `premature_drop_count`.

Les causes de l'agent suivent (`CAUSE_EXERCISES`) : `hold_release` juge le
relâchement (`release_threshold_too_far`, `release_confirmation_too_slow`,
`_too_fast`), `drop` la séparation clic / glissement et la confirmation de
relâchement. L'assistant explique en mots d'utilisateur (`CAUSE_WORDS`,
`explain(étape)`) **l'exercice en revue et lui seul** : l'essai qui attend sur
cet exercice, sinon le dernier essai jugé sur lui, sinon la dernière piste
ouverte dont la cause se juge sur lui ; une phrase qui porterait un chiffre est
refusée (journalisée) — le code chiffre, l'écran montre les mesures.

**Accessibilité, et ce qui ne commet jamais par accident** (reprise QA : Entrée
tenue enregistrait le profil sans que le rapport ait été lu, et passait une
étape « pas utile pour moi »). Le focus suit l'état **sans jamais tomber sur
une commande qui commet** : titre (`h2`, focalisable) d'un nouvel écran et du
rapport, la revue elle-même (`section`, focalisable) après un verdict,
« Retour » dans le choix d'une raison. Une touche répétée (Entrée, Espace tenues)
n'active rien, et une commande que `buttons()` vient de dessiner n'accepte pas
d'activation avant `ARM_MS` (300 ms) : un double-clic sur « Valider l'étape »
ne tombe plus sur le « Passer… » de l'écran suivant ; le clic ignoré pose le
focus sur le titre du nouvel écran (Slice 10), jamais sur le bouton ignoré
qu'Entrée activerait une fois armé. **Échap** referme d'abord
le choix d'une raison ou les ressentis ouverts ; sur l'état de base, une
première pression arme la sortie et le dit (« Appuyez encore sur Échap… »),
une seconde dans les deux secondes quitte ; la croix quitte directement. La
ligne de l'assistant appartient à la revue : refermée en la quittant et au
rapport, jamais laissée sur l'écran suivant ; les commandes sont des `button type="button"` dans un groupe nommé
(« Actions de la revue », « Pourquoi passer cette étape ? ») ; la revue est une
`section` nommée ; la destination est `aria-hidden` (la consigne dit quoi
faire). Rien de la revue ni de la destination n'anime (« mouvement réduit »
n'a rien à couper) ; les valeurs sont en chiffres tabulaires, sur les jetons de
contraste de la coque, jamais en vert.

Implémentation : `control_center_barehands_calibration.js` (§ 4bis
`REVIEW_LINES`, `SKIP_TEXT`, `formatMetric` ; § 6 revue, `resetStage`,
`finishHoldRelease`, `placeDrop`/`judgeDrop`/`finishDrop`) ; tests
`tests/unit/test_barehands_calibration_review_js.py`.

### Décision 57 — passer se justifie

« Passer » n'est plus un clic qui solde : il ouvre un choix de quatre raisons
(`SKIP_REASONS` : `not_relevant` « Pas utile pour moi », `cannot_perform` « Je
n'arrive pas à faire le geste », `tracking` « La caméra me voit mal »,
`later` « Plus tard ») et un « Retour ». Sans raison de la liste :
`barehands_calibration_skip_reason_required` (inconnue à la voix :
`barehands_calibration_skip_reason_unknown`). Une étape non soldée passée prend
le statut `skipped` et le motif `STAGE_REASON.SKIP_*` correspondant — **rangé
dans le profil** (miroir Python `STAGE_REASONS`) ; une revue réussie qu'on passe
**ne garde pas** sa mesure (passer veut dire « ne retiens pas ») ; une revue
ratée reste `failed`, la raison s'ajoute à la séance et au rapport. À la voix,
`calibration_next_exercise` prend `reason` (liste fermée, schéma du domaine et
de l'outil MCP) et **passe** avec elle, exactement comme le bouton — revue
réussie comprise ; le reçu dit `decision: skipped`. La consigne du mode
calibration dit de demander pourquoi, et d'annoncer la décision du reçu.

### Décision 58 — une horloge de séance ; pas de veille pendant la calibration

**Report des Slices 03 et 06.** Les images sont datées par l'horloge du
moteur, les retours, essais et revues par celle de la page ; l'historique les
mélangeait. Tout se date maintenant en **ms de séance** depuis `clockOrigin`
(horloge de la page, à l'ouverture de la séance du parcours) : un instant
d'image s'y convertit par le décalage mesuré à chaque image (`offset` = `now()`
− temps de l'image). La séance de l'agent reçoit la même origine (`deps.origin`
← `session().clockOrigin`), donc `feedback.t`, `appliedAt` et le nouvel
instant `t` des lignes de mesures de `calibration_status` sont sur la même
horloge. Retours et essais entrent dans l'historique (`feedback`,
`trial_applied`, `trial_rolled_back`, `trial_accepted`, par `flow.mark()`),
avec les décisions de revue : l'assistant voit une chronologie cohérente.

**Pas de veille.** Le contrôleur lit `deps.keepAwake` : tant qu'il dit vrai, le
minuteur de retour en veille (`sleepTimeoutMs`, 30 s sans main) est réarmé à
chaque image. La page le pose pendant la calibration (`startMeasuring`) et le
retire à sa fin (`stopMeasuring`) : lire une consigne ou une revue mains
posées ne renvoie plus en veille, et le compte repart de zéro à la fin du
parcours. Et le moteur **se réveille de lui-même** en veille tant que
`keepAwake` dit vrai (Bare Hands éteint puis rallumé pendant un parcours). Une
lecture qui lève se dit et vaut « non ».

**La veille demandée gagne** (Slice 10). `keepAwake` ne tient que contre la
veille **automatique**. Une mise en veille **explicite** — bouton, voix,
`JarvisBarehands.sleep()` — pendant une calibration ou un run du test ferme
d'abord ce parcours par sa sortie ordinaire (calibration : rien n'est
enregistré, l'essai en cours est défait ; test : rien n'est rangé), rend la
couture et l'éveil, affiche « Bare Hands en veille » avec la raison
(`barehands.sleep_ends_flow` au journal), puis endort le moteur. Sans cela, le
guetteur défaisait la demande à l'image suivante, sans un mot.

### Décision 59 — le rapport dit ce qui sera enregistré ; quitter ne touche à rien

Le rapport (neuvième écran) liste chaque étape mesurée avec son statut, le
nombre d'essais (« 3 essais ») et la raison d'un passage ; en dessous,
« Sera enregistré » (les valeurs mesurées en mots d'utilisateur : « seuil
d'appui du pincement pouce-index (main gauche) ») et « Déjà gardé pendant la
séance » (les essais acceptés, rangés au moment de l'accord —
`acceptedSummary()` de la séance de l'agent — que quitter ne défait pas). Deux
commandes explicites : **Enregistrer** et **Quitter sans enregistrer** ; le
focus va au titre, pas à Enregistrer. Le rapport a sa mise en page (`data-report`
sur la coque : liste puis récapitulatif, du haut vers le bas, la scène défile)
et aucun compte à rebours (`step({deadlineMs:null})` ne vaut plus 0).
`save()` est la porte publique d'Enregistrer, soumise à la même garde. Sans
aucune mesure retenue, Enregistrer n'est pas offert : enregistrer un profil
vide remplacerait le profil accepté d'avant par des valeurs d'usine.
`result()` rend la charge utile dérivée sans l'écrire (diagnostic, tests).
Quitter — croix, Échap, « Quitter », « Quitter sans enregistrer » — n'appelle
jamais `save` ; la page défait l'essai non gardé (`trials.discard`).

**Slice 10.** « Sera enregistré » ne passe plus sous le pli : à 1440 × 900, la
liste des exercices a une hauteur bornée (`min(34vh, 330px)`) et défile seule,
nommée « Détail par exercice », focalisable au clavier ; quand elle déborde, un
liseré en bas le dit (`data-scrolls="1"`). L'ordre reste liste puis
récapitulatif, en lecture comme à l'écran.

### Décision 60 — le plan du banc : une graine, des dispositions équivalentes

Slice 08 (adaptative). Module `control_center_barehands_benchmark.js`
(`window.JarvisBarehandsBenchmark`, inséré après les contrats, avant le
pointeur ; rien ne le lit au chargement), couvert par
`tests/unit/test_barehands_benchmark_js.py`.

**Le banc mesure la qualité d'interaction de Bare Hands pour un profil — jamais
l'habileté ni la précision de l'utilisateur.** Aucun champ, aucune clé ni aucun
texte rendu ne dit « skill » (un test lit le code, commentaires ôtés) ; le
score porte `subject: 'interaction_quality'`. Ce que la personne apporte
(réaction, dépassement, tremblement) entre forcément dans une mesure faite en
direct : chaque métrique est définie pour l'isoler autant que possible
(décision 61), et seul l'avant/après **du même utilisateur** isole un réglage
(décision 63).

- **Hasard déterministe** : `createRandom(seed)` (mulberry32, 32 bits, aucune
  horloge ni `Math.random`), une sous-graine par exercice (tirages
  indépendants d'un exercice à l'autre, tenu par test).
- **Plan** : `generatePlan(seed)` rend un plan du contrat, classe
  `bh-bench-1`, suite fixe : `target_acquisition` ×6, `nearby_targets` ×6,
  `moving_target` ×4, `drag_drop` ×5, `chained` ×4, `no_click_tracking` ×4
  (en dernier, comme les négatifs de la calibration, décision 47). Le
  glisser-déposer et l'enchaîné sont passés de 3 à 5 et 4 essais à la reprise
  QA : la latence de relâchement est une médiane d'épisodes, et trois épisodes
  la rendaient trop incertaine pour voir 40 ms. Durée simulée d'un run :
  93 s (utilisateur parfait) à 117 s (maladroit) — sous deux minutes.
- **Classe de plan** (`planClass`, ajoutée au contrat par la règle
  d'extension : facultative, absente = classe courante) : la **version des
  règles d'équivalence**. `benchmarkComparable` exige la même classe.
- **Fenêtre** : le résultat porte `viewport` (`width`, `height`, `scale` de
  la scène) ; `benchmarkComparable` exige la même **classe de fenêtre**
  (`benchmarkViewportClass`, contrat `BENCHMARK_VIEWPORT_CLASSES`) —
  grossière, pour qu'un léger redimensionnement ne casse pas une comparaison
  (round 3 de la QA : l'arrondi à 10 px la cassait) :

  | Classe | Fenêtre intérieure minimale | `planScale` | Exemples |
  |---|---|---|---|
  | `vp100` | 1280 × 700 | 1 | 1280 × 720, 1920 × 1080 |
  | `vp90` | 1152 × 630 | 0,9 | portable 1366 × 768 (fenêtre ~1366 × 657) |
  | `vp80` | 1024 × 560 | 0,8 | 1920 × 1080 à 150 % (fenêtre ~1262 × 624), 1100 × 560 |

  Une fenêtre prend la plus grande classe dont elle atteint le minimum ; le
  plan s'y tire à l'échelle `planScale` (`bandsFor`) : tailles, distances,
  écarts, vitesses, marges et tolérance de dépôt multipliées — chaque indice
  de difficulté de Fitts log2(D/W + 1) reste **identique** d'une classe à
  l'autre (test) — et aucune cible sous 12 px (à 0,8 la plus petite vaut
  12,8 px, le plancher ne mord pas). Chaque minimum est la plus petite
  fenêtre où la plus grande distance de la classe (540 px × échelle + 8 %)
  tient depuis n'importe quel point du champ (le centre est le pire cas).
  L'échelle de scène n'entre pas dans la classe (elle ne change que la taille
  du cadre d'entraînement).
- **Sous 1024 × 560**, le banc **refuse de commencer**
  (`barehands_benchmark_viewport_too_small`, levé par `layoutPlan` et
  `createBenchmarkRunner`) avec une phrase d'utilisateur
  (`viewportCheck(fenêtre).reason`, « Agrandissez la fenêtre à au moins
  1024 × 560 pixels… ») que la Slice 09 affiche — plutôt qu'une autre
  difficulté tirée en silence. `viewportCheck` rend aussi la classe et son
  échelle.
- **Disposition** : `layoutPlan(plan, fenêtre)`, pure — même plan + même
  fenêtre → même disposition, JSON canonique identique ; coordonnées
  arrondies au centième de pixel (un ulp d'écart entre moteurs JS ne change
  rien).

**Règle d'équivalence (`BANDS`, classe `bh-bench-1`).** Pour chaque exercice,
le **multi-ensemble des classes de difficulté est le même pour toutes les
graines** ; la graine ne tire que l'ordre de ces classes, les directions, les
positions et ±8 % (`distanceJitter`) sur les distances — **jamais sur les
tailles**. Une disposition qui ne tient pas se retire d'une autre direction :
256 directions tirées, puis un balayage au demi-degré. Un **repli** (distance
raccourcie vers le centre, leurre absent) existe comme dernier recours et il
est **compté** (`layout.fallbacks`, `fallbackKinds`) : au minimum de chaque
classe, **aucun** repli sur 2 000 graines (test, par classe), ni en
1920 × 1080 ; en dessous, le banc refuse.

| Exercice | Classes (px, px/s) | Autres règles |
|---|---|---|
| `target_acquisition` | tailles 16/24/36 × distances 220/380/540 — six couples, chaque taille et chaque distance deux fois | départ = cible précédente ; deux leurres de 24 px à ≥ 120 px de la cible et du départ ; échéance 4 s |
| `nearby_targets` | groupes de 3 étoiles de 20 px, écarts bord à bord 8/14/22, chacun deux fois | ligne ou triangle tiré, attendue tirée, approche 300 px ; 4 s |
| `moving_target` | 28 px à 120/200/280/200 px/s | trajectoire rectiligne réfléchie sur le champ ; 5 s |
| `drag_drop` | décalages 300/420/520 px du cadre d'entraînement | presque horizontal (±25°), destination de la taille du cadre, tolérance = `dropTolerancePx` (48 px par axe, la même que 6C) ; 7 s |
| `chained` | étoile 24 px → déplacer le cadre de 360 px → étoile 24 px | positions à ≥ 150 px ; 10 s |
| `no_click_tracking` | 2 « naturel » (7,2 s, main à plat qui balaie) + 2 « viser » (3 points × 2,4 s) | trois étoiles à ≥ 140 px, aucune ne doit être prise ; grâce de 800 ms en début d'essai |

### Décision 61 — le déroulé passe par le vrai moteur, et ne touche à rien

`createBenchmarkRunner(deps)` pose des cibles, écoute et compte ; **aucune
règle d'interaction n'est réécrite**.

- **Entrée** : une image du moteur par image de caméra — `engineFrame(mesure,
  sémantique)` recopie clé par clé la couture de mesure du contrôleur
  (`onMeasure`) et les contacts/événements de pincement de la même image
  (`controller.semantics().pinch`). En direct, la page le branche (Slice 09) ;
  sous node, `tests/fixtures/barehands_benchmark_driver.cjs` place un
  utilisateur synthétique devant le **vrai** `createController`. Une image
  sans main (`hands: []`) fait avancer l'horloge des échéances.
- **Ce que le déroulé lit** : la règle de la main du résolveur
  (`resolverHandOf`, extraite du bloc pur et **partagée** avec la page), le
  vrai `createTargetResolver` configuré par les options de cible effectives,
  `TARGET.near`, le vrai `createSelectionObserver`, le vrai
  `createInteractionEngine` sur le vrai `createPracticeFrame` et la vraie
  géométrie de scène, et le vrai segmenteur d'épisodes
  (`measurePinchEpisodes`, décision 43) sur un canal neuf aux options du
  moteur.
- **Échantillons** : chaque métrique est **la statistique de ses échantillons
  scalaires** (`METRIC_STAT` : médiane d'une durée/distance/rapport, moyenne
  d'un taux ou d'une proportion par essai, somme d'un compte par essai),
  échantillons arrondis au millième puis statistique calculée sur eux — le
  résultat rangé se relit à l'identique. Au plus 64 échantillons par métrique.
- **Déterministe** : même profil + même graine + même trace → même résultat,
  JSON canonique identique (deux runs, et une trace de poses rejouée en boucle
  ouverte).
- **Lecture seule, par structure.** Le déroulé ne reçoit que `contracts`,
  `core`, `target`, `geometry`, `calibration`, `profile`, `plan`, `viewport`,
  `pinchChannel`, `log` ; toute autre dépendance est refusée
  (`barehands_benchmark_read_only`). La vue de profil est une copie **de
  données** (les fonctions ne sont pas recopiées : une vue ne transporte pas de
  porte), gelée, derrière un `Proxy` qui refuse toute écriture avec le même
  code. Test : un banc entier sur la composition du vrai chemin effectif,
  essai en cours, laisse réglages, profil, essai, composition, session,
  options du moteur et persistance identiques, sans un appel à `configure`, et
  ne garde **aucune** image brute à la fin (`retained() === 0` ; les images
  d'un exercice sont effacées à sa fin).
- **Journal du chemin normal** : `barehands.benchmark_started`,
  `…_trial` (issue, durée), `…_exercise` (épisodes), `…_done`.

**Métriques** (toutes rendues, `null` = non mesurée) :

| Métrique | Définition |
|---|---|
| `acquisition_ms` | médiane, sur les essais **réussis**, de l'ouverture à la sélection de la cible attendue |
| `timeout_count` | essais arrivés à l'échéance sans sélection (reprise QA : ni un clic manqué — rien n'a été appuyé —, ni une acquisition censurée, qui faisait sauter la médiane de 100 à 41) ; dimension `acquisition` |
| `missed_click_count` | essais avec au moins un appui dans le vide |
| `wrong_target_count` | essais avec un appui sur une autre cible (constat `press` `other`) |
| `reacquisition_count` | retours de la présélection sur la cible attendue après l'avoir quittée, avant la sélection |
| `target_ambiguity` | médiane de l'ambiguïté `d1/d2` des appuis (voisines) |
| `press_latency_ms`, `release_latency_ms` | médianes des latences d'épisode (décision 35 : appui − début du minimum, relâchement − début de la réouverture) ; le relâchement se mesure aussi sur les clics des exercices de sélection (reprise QA : plus d'épisodes, même définition) |
| `pointer_lag_ms` | par essai mobile, médiane de l'écart brut − filtré divisé par la vitesse (images à ≥ 150 px/s) ; médiane des essais |
| `drag_success_rate` | essais déposés dans la tolérance / essais |
| `premature_drop_count` | essais avec un lâcher (validation ou annulation) hors de la destination, repris ou non |
| `placement_error_px` | médiane de l'écart centre du cadre – centre de la destination à la fin de l'essai |
| `transition_ms` | médiane de la fin d'une étape (sélection, dépôt) au premier appui de la suivante |
| `false_press_rate`, `false_secondary_press_rate` | par essai sans clic, appuis primaires / secondaires par minute d'exposition **après la grâce** ; moyenne des essais |
| `false_click_count` | appuis qui ont pris une étoile pendant l'exposition |
| `unintended_target_rate`, `unintended_pointer_rate` | cibles prises / curseurs montrés par minute de mouvement **naturel**, après la grâce ; bords montants remis à zéro à chaque essai (reprise QA : le passage visée → naturel comptait un faux curseur) ; un curseur encore affiché à la fin de la grâce compte |
| `pointer_jitter_px` | par point visé, p95 du résidu **passe-haut** (écart à la moyenne centrée de 5 images) du jeton affiché, **seulement une fois posé** : vitesse du jeton lissé sous 60 px/s depuis 300 ms ; médiane des points. **Un point où le jeton, affiché, ne se pose jamais** compte le p95 de son résidu sur tout le point, et au moins 6 px (`UNSETTLED_JITTER_PX`, l'ancre « inutilisable ») — round 3 : un pointeur très instable lisait `null` au lieu du pire ; un tremblement de 8 px sous un filtre lâche ou de 15 px avec les défauts rend désormais une stabilité 0, et la comparaison y voit une régression. Un point où le jeton n'a presque pas été affiché ne mesure rien. Reprise QA : l'ancienne fenêtre fixe 1 000–1 600 ms comptait l'arrivée, et 250 ms de réaction suffisaient à mettre la dimension à 0 ; mesuré à la reprise, une réaction de 0, 150 ou 300 ms rend 0,5–0,8 px (score 100), un tremblement de 4 px 2,6 px |

### Décision 62 — le score : des rampes, une moyenne géométrique, un plafond

`scoreResult(résultat)`, pur. **Métrique** : rampe linéaire entre deux ancres
dans son unité, `good` → 100, `bad` → 0, bornée ; `per: 'trial'` divise
d'abord un compte par le nombre d'essais.

**Les ancres se calent sur l'utilisateur réaliste de référence**, pas sur un
geste parfait (reprise QA). L'utilisateur de référence
(`USERS.typical` de `tests/fixtures/barehands_benchmark_driver.cjs`) réagit en
150–300 ms, dépasse la cible (ressort ω = 16 rad/s, ζ = 0,7), vise avec une
erreur de 5 px, tremble de 1 px (+30 %/min de fatigue), relâche en 90–180 ms,
et ferme la main par erreur deux fois par minute. `good` = ce qu'un système
bien réglé rend pour lui ; `bad` = inutilisable. Mesuré
(`barehands_benchmark_calibrate.cjs users 10`) :

| Utilisateur | global (moyenne, min–max) | dimension la plus basse |
|---|---|---|
| parfait (contrôle) | 99,6 | relâchement 97,2 |
| **typique** (référence) | 95,7 (93,5–98,1) | faux positifs 86,7 (73,5–100) |
| fatigué | 76,1 (52,5–92,5) | faux positifs 67,4 |
| maladroit | 65,7 (27,8–92,9) | faux positifs 45,1 |

| Métrique | good | bad | Pourquoi |
|---|---|---|---|
| `acquisition_ms` | 1 400 | 3 500 | la référence met ~1,5 s (réaction + Fitts + vérification) ; au-delà de 3,5 s on recommence |
| `timeout_count`, `wrong_target_count`, `missed_click_count`, `premature_drop_count` / essai | 0 | 0,5 | un essai sur deux raté est inutilisable |
| `reacquisition_count` / essai | 0 | 2 | deux allers-retours par cible = une présélection qui échappe |
| `false_click_count` / essai | 0 | 1 | un clic non voulu par essai d'exposition |
| `target_ambiguity` | 0,5 | 0,95 | à 0,95 la voisine est aussi proche que la cible |
| taux par minute (faux appuis, cibles, curseurs) | 0 | 10 | un faux événement toutes les 6 s de mouvement ordinaire rend l'interface inutilisable |
| `release_latency_ms` | 80 | 350 | la référence relâche en ~115 ms avec le réglage d'usine ; 350 ms se ressent « ça colle » |
| `press_latency_ms` | 60 | 260 | idem pour l'appui |
| `pointer_lag_ms` | 40 | 160 | au-delà de ~150 ms le jeton « traîne » |
| `pointer_jitter_px` | 1 | 6 | la référence posée tremble de 0,5–0,8 px ; 6 px dépasse le rayon d'une petite étoile |
| `drag_success_rate` | 1 | 0,4 | |
| `placement_error_px` | 16 | 72 | 48 px = tolérance de dépôt |
| `transition_ms` | 1 400 | 3 600 | inclut le geste vers l'étape suivante |

**Dimension** = moyenne géométrique **décalée** des scores de ses métriques
(chaque occurrence exercice × métrique), `exp(moyenne(ln(s + 1))) − 1` : 0 →
0, 100 → 100 ; une métrique nulle pèse (latences parfaites et lâchers trop tôt
une fois sur deux : 20,7, là où la moyenne arithmétique dirait 66,7). Une
dimension sans métrique mesurée vaut `null`.

**Global** = `min(G, faible + 25)` où `G` est la moyenne géométrique décalée
des dimensions et `faible` la plus faible — et **`null` dès qu'une dimension
manque** (reprise QA : écarter une dimension non mesurée laissait le plafond
s'appliquer à ce qui restait, 99,6 sur six dimensions) ; les manquantes sont
nommées (`global.unmeasured`). Pourquoi cette forme :

- la moyenne **arithmétique** laisse une dimension à 0 et sept à 100 donner
  87,5 — un système qui clique tout seul noté « bon » ;
- la moyenne **géométrique** seule la ramène à ~56 : encore « moyen » ;
- le **minimum** seul jetterait tout le reste ;
- le **plafond** tient la règle du produit : le global ne dépasse jamais la
  plus faible de plus de 25 points, et un déséquilibre (0 et 100) coûte plus
  qu'une égalité (50 et 50) à moyenne arithmétique égale.

Tests (utilisateur réaliste) : la référence obtient ≥ 80 partout ; un
relâchement de 250 ms, un tremblement de 4 px, une personne maladroite sans
assistance font tomber leur dimension sous 75 ; chaque ancre va dans le sens
`better` du contrat.

**Interprétation, et limites.** Un score est une propriété du profil **sous ce
banc, pour cette personne** : 100 veut dire « aucune métrique hors de son
ancre `good` », pas « parfait ». En direct, acquisition et transition
contiennent le geste de la personne ; les faux positifs contiennent ses
fermetures de main involontaires. Seul l'avant/après du même utilisateur
isole le réglage.

### Décision 63 — avant/après : un rééchantillonnage à graine, des verdicts prudents

`compareResults(a, b)`, pur. Non comparables (classe, suite ou classe de
fenêtre différente) → `{comparable: false, code:
'barehands_benchmark_not_comparable', reason}`. Sinon l'ordre est celui de
`runAt`, et la comparaison **rééchantillonne** les échantillons des deux runs
(1 000 répliques, deux échantillons indépendants : les essais ne s'apparient
pas, les dispositions diffèrent), à **graine** (l'empreinte des deux
résultats : même paire → mêmes intervalles).

**Minimum d'échantillons (round 3).** Une occurrence de métrique n'entre dans
un intervalle que si **chaque** run en a au moins **3** échantillons
(`MIN_CI_SAMPLES`) ; sinon elle est `inconclusive` (`reason:
'too_few_samples'`), sans verdict, et la dimension ne s'appuie pas sur elle.
Mesuré : avec une ou deux valeurs, l'intervalle excluait zéro sur 60 paires
identiques sur 60 (n = 1) et 7 sur 60 (n = 2) ; trois est le plus petit n où
une médiane a une dispersion.

**Modèle de chaque métrique** (`METRIC_MODEL`) : une médiane se rééchantillonne
par **bootstrap lissé** — chaque tirage reçoit un bruit gaussien de largeur
h = 1,06·σ·n^(−1/5) (Silverman), σ étant l'écart type des échantillons,
**jamais sous un plancher** de 10 % de la médiane plus une constante par unité
(5 ms, 0,5 px, 0,02, 0,5/min) : sur 3 à 5 valeurs, le bootstrap brut ne
connaît que ces valeurs, et trois valeurs identiques de chaque côté
« prouvaient » 7 ms d'écart ; un compte d'événements ne le peut pas (zéro événement sur
quatre essais rendrait un taux « exactement nul » à chaque tirage, et un seul
événement de l'autre côté passerait pour une preuve — c'était 15 % de faux
verdicts sur les faux positifs à la première mesure). Les comptes suivent leur
loi avec l'a priori de Jeffreys (½) : drapeau par essai p ~ Bêta(k + ½,
n − k + ½) ; compte λ ~ Gamma(K + ½) ; taux par minute relu en comptes par
l'exposition nominale de la classe (6,4 s par essai) puis Gamma.

**Verdict** (amendé à la Slice 09, reprise QA — « Atteinte · amélioré ·
46 → 34 ») : une dimension n'est « améliorée » (ou « dégradée ») que si
aucune métrique ne dit l'inverse, si son écart de score ne va pas en sens
contraire au-delà de la marge pratique (`contradicts_score`), et si aucune
métrique **sans conclusion** n'a bougé en sens contraire au-delà de cette
marge (`metric_against`, la métrique est nommée) ; métriques opposées →
`metrics_disagree`. Sinon « pas de conclusion » ; la dimension porte `reason`
et `against`. Pour chaque nom de métrique d'une dimension : l'écart de score
moyen sur ses exercices, son intervalle au niveau 1 − 5 %/m (Bonferroni sur
les m métriques de la dimension). Métrique `improved` si la borne basse
atteint +2 points (`PRACTICAL_MARGIN`), `regressed` si la borne haute descend
à −2 ; sinon `unchanged` si l'écart reste sous 10 points
(`EQUIVALENCE_BAND`), `inconclusive` au-delà. Dimension : `improved` (ou
`regressed`) si au moins une métrique l'est et aucune ne dit l'inverse ; les
deux → `inconclusive` ; sinon même règle d'écart. Global : son propre
intervalle à 95 %. Chaque dimension rend aussi son intervalle à 95 %, et
chaque métrique ses valeurs avant/après par exercice. `unsampled` nomme une
métrique sans échantillons (tenue fixe, jamais inventée). La note
d'apprentissage reste : dispositions différentes → « atténué, pas éliminé ».

**Mesures** (`barehands_benchmark_calibrate.cjs`, reproductibles ; round 3) :

- **couverture** (mode `coverage`, 60 paires par n, latences log-normales
  σ = 0,35 identiques des deux côtés) : intervalle excluant zéro 0 % (n = 1–3,
  n = 1–2 sans intervalle), 3,3 % (n = 4), 1,7 % (n = 5), 0 % (n = 6–10) ;
  faux verdicts de la dimension ≤ 3,3 % à tout n ; puissance pour −22 % : 7 %
  (n = 3) à 27 % (n = 10) — sur une loi aussi dispersée, un run seul ne voit
  qu'un grand écart ;
- **faux verdicts** (même utilisateur, même profil, 30 paires de graines) :
  **0 %** d'« amélioré »/« régressé » dans chaque dimension et au global pour
  l'utilisateur typique et le fatigué ; pour le profil « fatigué » de la QA
  (réaction 320 ms, fatigue 2,5/min, relâchement 200 ms, 6 fermetures
  parasites/min) : 0/30 partout (acquisition : 7/30 avant le round 3) sauf
  la stabilité 1/30 (3,3 %) ;
- **puissance, `releaseMs` 150 → 110** (15 paires) : `release_reliability`
  « amélioré » **15/15** (100 %), aucune autre dimension « amélioré » ni
  « régressé » ;
- **puissance, assistance 0 → 0,5** (15 paires) : `acquisition` « amélioré »
  4/15 (27 %), `selection_accuracy` 0/15 (11/15 « inconclusif ») — l'effet
  passe par des ratés et des délais rares sur 6 à 14 essais, que deux runs de
  deux minutes ne séparent pas du hasard. C'est la limite honnête du banc :
  un réglage qui change des événements rares demande plusieurs runs ;
- **réaction seule** (0/150/300 ms) : tremblement 0,5–0,8 px, stabilité 100.

Les anciennes bandes de bruit fixes (mesurées sur un utilisateur parfait, donc
sur la seule variance de disposition) sont retirées : avec un utilisateur
réaliste elles rendaient 13 faux verdicts sur 54 et manquaient un vrai gain de
relâchement de 191 → 158 ms.

### Décision 64 — les résumés se rangent côté serveur, bornés

`benchmark_result` est `persistent` (décision 41) : l'avant/après doit
survivre au rechargement. `GET` / `POST` / `DELETE /api/barehands/benchmarks`
(`control_center.py`), module `jarvis/runtime/barehands_benchmark.py` — le
miroir Python annoncé par la décision 42.

- **Ce qui se range** : un résultat du contrat, **reconstruit clé par clé**
  (`normalize`) — métriques, **échantillons scalaires** (64 au plus par
  métrique, chacun dans les bornes de sa métrique : une valeur par essai, par
  épisode ou par point visé, jamais une image), fenêtre, graine, classe,
  profil. Clé inconnue → `barehands_session_key_unknown` ; métrique
  manquante, borne, compte, essai, graine, profil, classe, fenêtre,
  échantillons → les codes du contrat, dans `X-Jarvis-Error-Code`. **Une
  valeur d'un autre type** (liste pour un mot, entier démesuré, objet pour une
  liste) se refuse avec un code, jamais par une exception non codée (reprise
  QA : `TypeError`/`OverflowError` rendaient un 500). Jamais un score.
- **Où** : `<runtime_root>/barehands-benchmarks.json`, écriture atomique
  (fichier temporaire puis `os.replace`, rien ne traîne), au plus **20**
  résumés ; les plus anciens par `runAt` sortent. Un run posté deux fois n'est
  rangé qu'une fois (identifiant = empreinte du contenu canonique). `DELETE`
  efface tout — les résumés **et** les copies d'un fichier illisible
  (rétention).
- **Fichier illisible** : relu, il vaut « rien de lisible » et se **dit**
  (`skipped`, ligne `barehands.benchmark_unreadable`) ; avant qu'une écriture
  ne l'écrase, il est **copié** (`barehands-benchmarks.unreadable-N.json`,
  3 copies au plus, la plus ancienne remplacée), et l'écriture le journalise.
  Une copie est le fichier **tel quel**, non filtré — il est illisible, on ne
  peut pas le relire par la liste blanche : elle reste locale, ne sort jamais
  par la route, sert à diagnostiquer une corruption, et `DELETE` l'efface.
- **Échantillons vérifiés** (round 3, contrat et miroir, parité au bit) : un
  compte a des échantillons entiers ; pas plus d'échantillons que l'exercice
  n'a pu en produire (`BENCHMARK_SAMPLES_PER_TRIAL` : un par essai, trois par
  essai pour l'ambiguïté et le tremblement, deux pour la transition, par
  épisode pour les latences) ; et la métrique rangée **est** la statistique de
  ses échantillons (`benchmarkStat`, `BENCHMARK_METRIC_STAT`), sinon
  `barehands_benchmark_samples_mismatch`. Le miroir Python refait le calcul à
  l'identique (somme de gauche à droite, arrondi « moitié vers le haut »).
- **Pannes** : un refus → 400 codé et ligne `barehands.benchmark_rejected`
  (niveau erreur, donc Error Logs) ; une panne de disque ou imprévue → 500
  **codé** `barehands_benchmark_store_failed`, type et message de l'exception,
  ligne d'erreur. Chemin normal : `barehands.benchmark_recorded`,
  `…_cleared`.
- **Origine** : la route est dans `READ_GUARDED_ROUTES` (ce sont des mesures
  de l'interaction d'une personne) ; un refus d'origine porte le code nommé
  `barehands_forbidden_origin` dans `X-Jarvis-Error-Code`, comme le canal de
  commandes.
- **Parité** : tables (exercices, métriques, bornes, classes, sources,
  plafonds d'exercices, d'essais et d'échantillons) et verdicts
  d'acceptation/refus comparés au contrat sous node
  (`tests/unit/test_barehands_benchmark.py`). `runAt` est borné à
  `Number.MAX_SAFE_INTEGER` des deux côtés.
- Côté page, `createSummaryStore({fetch})` (`list`, `save`, `clear`) : valide
  le résultat par le contrat **avant** l'envoi, lit `response.ok`, et remonte
  un refus avec le code du serveur. Il n'est jamais donné au déroulé.

### Décision 65 — « Tester » : une surface distincte, à côté de « Calibrer »

Le test est la troisième surface du modèle produit (Calibrer, **Tester**,
Playground reporté). Il **mesure** le profil en vigueur et ne change rien ;
la calibration change les réglages et les retest. Les deux se touchent (on
calibre, puis on vérifie) et ne se confondent pas :

- **Entrées.** Menu du clic droit du bouton Bare Hands : « Tester… » juste
  après « Calibrer… » (cinq entrées, décision 8 amendée), porte
  `JarvisBarehands.benchmark()`. Onglet Expérimental : une section **Test** à
  part (`SECTION.benchmark` = `barehandsBenchmarkSection`), bouton
  `#barehandsBenchmark` « Tester… » **à contour** — « Calibrer… » garde le
  bouton plein. Même porte pour les deux (`startBenchmark`). Le Tutoriel reste
  retiré (décision 10). **Pas de commande vocale ni d'outil MCP** à cette
  Slice : la parité complète (commandes JS, domaine, MCP, méta, catalogue)
  n'était pas une addition triviale ; reporté (Slice 10).
- **Refus**, sous **ses** codes, dits à l'écran (toast) et rendus
  `{ok:false, code, reason}` : Bare Hands éteint
  `barehands_benchmark_lifecycle_off` (connaissable d'avance : l'entrée du
  menu est grisée `aria-disabled` avec sa raison), caméra indisponible
  `barehands_benchmark_no_camera` (à l'exécution), un parcours déjà ouvert
  `barehands_flow_busy` (« Le test est déjà à l'écran. Quittez-le… », et
  réciproquement pour la calibration), module absent
  `barehands_benchmark_unavailable`. Le test **ne dépend pas** de « Proposer
  la calibration ».
- **Même coque, autre machine.** Le test emprunte la coque plein cadre
  (`createFlowOverlay` : voile, sortie permanente, compteur, focus, `inert`)
  mais pas la machine d'étapes de la calibration : son flux est
  `createBenchmarkFlow` (`control_center_barehands_benchmark_ui.js`,
  `window.JarvisBarehandsBenchmarkUi`, inséré après le banc et avant le
  pointeur), ses écrans `SCREEN` = `start`, `brief`, `run`, `paused`,
  `report`, `compare`, `history`, `failed` (attribut `data-bench` sur la
  racine de la coque). `openFlow()` connaît les deux ; `exitOverlay()` ferme
  l'un ou l'autre.
- **Lecture seule, par structure.** La page ne donne au flux qu'une fabrique
  de déroulé (`createBenchmarkRunner` sur `profileView` du chemin effectif —
  vue gelée qui refuse toute écriture, décision 61), le magasin de **résumés**
  (`createSummaryStore`), une horloge, la fenêtre et `startCalibrationAt`.
  Aucun `saveSettings`, `saveProfile` ni `trials`. La source du profil
  mesuré : `trial` si un essai est actif, sinon `saved` dès que la
  composition effective diffère de celle des valeurs d'usine (empreintes),
  sinon `defaults`.

### Décision 66 — le run : l'état du déroulé dessiné, le moteur tenu éveillé

- **Avant de commencer**, `viewportCheck` : sous 1024 × 560, la phrase
  française du banc s'affiche (`role="alert"`), « Commencer » n'est pas offert
  (« Vérifier à nouveau » l'est), rien n'est tenu éveillé.
- **Pendant un run** (consigne, exercice, pause) seulement : couture de mesure
  ouverte sous le nom `benchmark` (`openMeasureSeam`), moteur tenu éveillé
  (`controllerDeps.keepAwake` = « un run est en cours »), réveil demandé si le
  moteur dort. Les deux se **rendent à chaque fin de run** — fini, panne,
  Quitter, Échap, croix, commande vocale « ferme la surimpression »,
  calibration conseillée — par `onRunEnd`/`onClose` (`closeBenchSeam` ne retire
  `keepAwake` que s'il est le sien). `JarvisBarehands.benchmarkState()` le dit
  (`open`, `screen`, `running`, `measuring`, `keptAwake`).
- **Les images.** Chaque image de la couture passe par
  `BM.engineFrame(mesure, controller.semantics())` puis `runner.frame`, dans un
  `try/catch` **journalisé** : une panne (`barehands.benchmark_frame_failed`,
  niveau erreur → Error Logs par `/api/barehands/failures`) arrête le run
  proprement, l'écran « Le test s'est interrompu » dit la cause et le code
  (`role="alert"`), plus aucune image n'entre, Relancer / Fermer. Une fabrique
  qui refuse finit au même écran. La couture ne tire que sur une main
  observée : le **chien de garde** du flux (100 ms) pousse une image vide après
  250 ms sans image (les échéances avancent) et, après 1,2 s sans main, la
  consigne cède la place à « Aucune main vue : montrez votre main à la caméra.
  Le test continue. » Échéance du run entier : 6 minutes, puis panne codée
  `barehands_benchmark_run_timeout`.
- **Le temps du déroulé** est l'horloge du moteur **moins** ce que les
  consignes et la pause ont duré (décalage appliqué à `t`, aux `t` des mains et
  des événements) : le déroulé voit un temps continu, un essai en cours reprend
  où il en était. Une image plus ancienne que la précédente est ignorée.
- **Consigne d'exercice** (`brief`) : titre, une phrase, « Exercice n sur 6 ·
  k essais », compte à rebours de 3 s (échéance de la coque), « Commencer
  maintenant ». Au premier exercice, `runner.start` est appelé à la fin de la
  consigne.
- **Ce qui est dessiné** (couche `jb-field`, `aria-hidden`, en pixels de la
  fenêtre, jamais de `data-object-id` ni de `sc-node` — la page ne la prend
  pas pour une cible réelle) : l'étoile **à prendre** pleine, bleue, avec un
  repère en pointillé ; les **leurres** en cercles vides ; en « bouger sans
  cliquer », des points discrets (`data-quiet`) et, en visée, le **point
  entouré** (`aimSpot`) ; la **fenêtre** d'entraînement du déroulé (cadre
  « Fenêtre ») et la **destination** : un cadre en pointillé de la taille de
  la fenêtre **plus `runner.dropTolerancePx()` de chaque côté** (la fenêtre
  doit y tenir entière), avec l'empreinte de la fenêtre au centre ; les
  étapes de l'enchaînement l'une après l'autre. La **présélection** du vrai
  résolveur (`state().preview`, ajouté au déroulé en lecture) se voit en anneau
  plein. **Aucun score pendant le run** : bandeau compact « Étape n sur 8 »,
  titre, rail de progression (essais soldés / 27), « Essai k sur n · consigne »
  en bas, Pause et × en haut à droite — les bandes de 64 px du bord sont hors
  du champ des cibles.
- **Reprise QA (Slice 09).** Bare Hands éteint (`off`) ou en panne (`error`)
  pendant un run : la page appelle `abort` (`barehands_benchmark_lifecycle_off`
  / `_camera_lost`, journal niveau `warn`), le run s'arrête sur l'écran
  d'interruption, rien n'est rangé, couture et éveil rendus ; `starting`,
  veille et actif ne l'arrêtent pas. La fenêtre qui change de **classe** ou
  **rétrécit** sous la disposition tirée arrête le run
  (`barehands_benchmark_viewport_changed`, « 1280 × 720 → 1100 × 620 ») ; plus
  grande dans la même classe, il continue. L'échéance de 6 min porte sur le
  **temps des exercices** (horloge du déroulé, pauses et consignes exclues) ;
  une pause n'arrête jamais le run, un rappel doux vient au bout de 5 min.
  L'accueil suit la fenêtre (redessiné quand sa taille change) et un refus y
  est le premier élément. Le voile du test est **opaque** (la marque, les
  pastilles et les barres de la page ne transparaissent plus sous le bandeau ni
  sous « Pause ») ; ni compteur de secondes ni « n s restantes » ; une seule
  numérotation, « Exercice n sur 6 », les autres écrans portant un mot
  (« Avant de commencer », « Résultats », « Test interrompu »).
- **Round 3 : une seule porte d'entrée, jamais d'allumage.** Chaque run —
  « Commencer », et « Relancer le test » depuis le rapport, l'avant/après ou
  l'écran d'interruption — passe par `canStart` (page : `benchmarkEntry`),
  qui refuse Bare Hands éteint (`barehands_benchmark_lifecycle_off`) ou sans
  caméra (`barehands_benchmark_no_camera`) avec les mêmes phrases (toast et
  ligne de la coque) ; un refus laisse l'écran tel quel. `openBenchSeam` ne
  réveille qu'un moteur **en veille**, Bare Hands allumé : jamais depuis
  Éteint. Audit de la calibration : son éveil (`keepAwake`) n'agit que dans
  la boucle de veille du moteur, qui ne tourne pas Éteint — un moteur éteint
  avec `keepAwake` vrai ne redemande pas la caméra (test).
- **Pause et sortie.** Pause (bouton, ou **première** pression d'Échap pendant
  une consigne ou un exercice) : le temps du déroulé s'arrête, rien à viser,
  Reprendre (repasse par la consigne) / Quitter le test ; en pause, Échap
  **quitte**. Hors run, deux pressions d'Échap sous 2 s ferment ; plus tard,
  la seconde ré-arme. Quitter n'enregistre rien.
- **Moins de mouvement.** Les cibles mobiles bougent toujours — c'est
  l'exercice, et le mouvement est l'information. Rien d'autre ne bouge : la
  feuille du test n'a ni `@keyframes` ni animation, et `prefers-reduced-motion`
  coupe ses transitions (la coque coupe les siennes).
- **Clavier et focus.** Toutes les commandes sont des `button type=button` de
  la coque (armées à 300 ms, répétition ignorée) ; à chaque écran le focus va
  au **titre** (jamais à une commande qui engage).

### Décision 67 — le rapport : les dimensions d'abord, jamais « l'habileté »

- **Titre** « Résultats du test », sous-titre « Qualité d'interaction de Bare
  Hands avec ces réglages. Le test ne juge pas vos gestes. » ; une ligne
  date · classe de fenêtre (« grande fenêtre (1280 × 720) ») · réglages
  mesurés ; l'état de l'enregistrement (`aria-live`).
- **Les huit dimensions**, dans l'ordre du contrat, chacune avec un nom simple,
  une phrase de sens, son score « n / 100 » et une barre :

| Dimension | Nom | Ce qu'elle dit |
|---|---|---|
| `acquisition` | Atteinte de la cible | le temps et les reprises pour amener le pointeur sur une cible et la prendre |
| `selection_accuracy` | Justesse de sélection | un pincement prend la cible visée, pas une voisine ni le vide |
| `false_positive_resistance` | Résistance aux faux clics | une main qui bouge ou vise sans pincer ne déclenche rien |
| `release_reliability` | Fiabilité du relâchement | le relâchement est reconnu vite, et jamais trop tôt pendant une saisie |
| `drag_drop` | Glisser-déposer | une fenêtre saisie se dépose là où on la vise |
| `pointer_stability` | Stabilité du pointeur | le pointeur reste calme quand la main vise un point |
| `reactivity` | Réactivité | le pointeur suit la main et l'appui est reconnu sans retard |
| `transitions` | Enchaînements | passer d'un geste au suivant sans temps mort |

- **Mesures brutes à la demande** : « Mesures » (`aria-expanded`,
  `aria-controls`) déplie chaque métrique de la dimension, par exercice, en
  mots d'utilisateur et dans son unité (ms, px, %, par minute, « k sur n
  essais »).
- **Dimension faible** : score **sous 60** (`WEAK_BELOW` ; les rampes valent
  100 à l'ancre « bon » et 0 à l'ancre « inutilisable », décision 62). La ligne
  passe à l'ambre, une phrase dit ce qui ne va pas, nomme la métrique qui pèse
  le plus et sa valeur, et offre « Calibrer « exercice »… ». **Dimension →
  exercice de calibration** (`DIMENSION_CALIBRATION`) : atteinte et justesse →
  `aim` (« Viser et cliquer ») ; faux clics → `natural_motion` (« 7A · Bouger
  librement ») ; relâchement → `hold_release` (« Tenir puis relâcher ») ;
  glisser-déposer → `drop` (« 6C · Déposer ») ; stabilité → `aim_no_click`
  (« 7B · Viser sans cliquer ») ; réactivité → `pinch_primary` (« Pincement
  pouce-index ») ; enchaînements → `drag` (« 6A · Déplacer »). Le bouton ferme
  le test et appelle `startCalibrationAt(étape)` : la calibration s'ouvre par
  sa porte (`startCalibration`, mêmes refus), puis chaque écran d'avant est
  passé par la porte **publique** `skip('later')` — raison rangée au rapport
  de calibration ; la note de la coque dit que ce qui était enregistré pour
  ces exercices est gardé (enregistrement fusionné, décision 69). Aucune
  seconde machine à états ; rien ne s'enregistre sans « Enregistrer ».
- **Le global, secondaire**, sous la liste : « Indice global : n / 100 », avec
  « limité par la dimension la plus faible (…) » quand le plafond a joué ;
  `null` → « Indice global non calculé — non mesuré : Enchaînements. » (les
  dimensions manquantes nommées), jamais un nombre inventé.
- **Vocabulaire.** Aucun texte de l'écran ne parle d'habileté, de compétence,
  de niveau ni de précision de l'utilisateur ; un test le vérifie sur le texte
  rendu de chaque écran et sur tout le vocabulaire du module.

### Décision 68 — ranger, relire, comparer avant/après

- **Ranger.** À la fin d'un run le résultat se range **automatiquement** par
  `createSummaryStore().save` (c'est un résumé de mesure, pas un réglage ;
  serveur borné à 20, décision 64). « Enregistrement du résultat… » →
  « Résultat enregistré : il servira aux prochaines comparaisons. » ; une
  panne se dit avec la cause et le code du serveur, se journalise
  (`barehands.benchmark_save_failed`, erreur) et offre « Réessayer
  l'enregistrement ». La liste (`list`) se relit à l'ouverture et après chaque
  enregistrement ; une panne de liste se dit sur l'accueil et n'empêche pas de
  tester ; des entrées illisibles écartées sont comptées.
- **Relire.** « Tous les résultats » (et « Résultats précédents » depuis
  l'accueil) liste les tests rangés, du plus récent au plus ancien (date,
  fenêtre, réglages, global) ; chacun rouvre son rapport. « Effacer tous les
  résultats… » en deux temps (seconde pression sous 4 s), `clear`.
- **Partenaire par défaut** : le plus récent test **comparable**
  (`benchmarkComparable` : même classe de plan, même classe de fenêtre, même
  suite) **antérieur** à celui qu'on regarde. Le rapport l'annonce ; sans
  partenaire, il dit « Premier test… » ou « Aucun test précédent comparable :
  N autres ont été faits dans une autre taille de fenêtre ».
- **Avant / après** (`compareResults`) : par dimension, « avant → après » et un
  verdict en clair — **Amélioré**, **Dégradé**, **Inchangé**, **Pas de
  conclusion** (« Trop peu d'essais mesurés de part et d'autre » si une
  métrique est `too_few_samples`, sinon « L'écart est trop incertain pour
  conclure », toujours suivi de « Relancez le test pour trancher. »), **Non
  mesuré** ; le global en dernier, secondaire. **Mises en garde toujours
  affichées** : la note de disposition de `compareResults` (« Dispositions
  différentes… atténué, pas éliminé » / « Même disposition rejouée… »), « Comparez
  deux tests faits par la même personne : le temps de réaction et le geste de
  chacun entrent dans les mesures. », et soit « Les deux tests ont mesuré les
  mêmes réglages… », soit « Réglages : X avant, Y après ».
- **Choisir un autre partenaire** : la liste « Comparer avec » montre les
  tests comparables (`aria-pressed` sur le choisi) puis les autres, chacun avec
  la raison qui l'écarte (« une autre taille de fenêtre », « une autre version
  du test », « une autre suite d'exercices »). Deux tests non comparables ne
  produisent jamais de verdicts.
- **Relancer** crée une nouvelle graine, donc une disposition équivalente mais
  différente (décision 60).
- **Reprise QA (Slice 09).** Les pannes du magasin se disent en mots
  d'utilisateur (« le serveur n'a pas pu ranger ou relire les résultats »,
  « … a refusé ce résultat », « … ne répond pas ») ; le message technique et
  le code vont au journal. Un enregistrement ou une liste qui aboutit tard ne
  redessine rien : l'état, le résumé d'avant/après (partenaire recalculé s'il
  n'est plus rangé ou plus comparable) et les commandes se mettent à jour en
  place — mesures dépliées et focus restent. Un résultat dont l'enregistrement
  a échoué est gardé (`unsaved`) : premier de l'historique (« non
  enregistré »), il garde « Réessayer l'enregistrement » quand on le rouvre.
  Une métrique d'événements (compte ou taux) dont tous les échantillons valent
  0 ajoute « aucun événement mesuré » ; une dimension dont le score ne repose
  que sur de telles métriques le dit sous sa ligne. Le refus « déjà à
  l'écran » dit comment fermer ce qui est ouvert et ce qu'on voulait lancer
  (« Le test est déjà à l'écran. Fermez-le (croix en haut à droite, touche
  Échap, …) avant de lancer la calibration. »).

### Décision 69 — l'enregistrement de la calibration est fusionné (Slice 09, reprise QA)

**Le défaut.** Une calibration réécrivait le profil entier : calibrer le seul
pincement primaire (ou suivre le lien d'une dimension faible du test, qui passe
les écrans d'avant) remettait aux valeurs d'usine le pincement secondaire, le
tremblement, la tolérance clic/glissement et l'autre main.

**La règle** (décision de l'agent 0, autonomie déléguée) : enregistrer une
calibration ne remplace **que** les valeurs mesurées dans la séance.

- **Ce qu'une étape réussie remplace** (`STAGE_KEYS` du parcours) : `neutral`
  → `jitterPx` ; `pinch_primary` → `pressRatio`/`releaseRatio` ;
  `pinch_secondary` → la paire secondaire ; `aim` **et** `drag` réussies →
  `travelSlopNorm` ; `aim` → `reachNorm` ; `quality` accompagne une main dont
  au moins une valeur est remplacée. Par main : seule la main qui a produit la
  mesure change, l'autre est gardée. L'état (`stages`) des étapes réussies est
  remplacé ; une étape **passée** (bouton ou voix, quelle que soit la raison)
  ou **ratée** garde son état et ses valeurs enregistrés. `tuning` : comme
  avant (décision 48 — la page reporte les valeurs acceptées).
- **Le contrat de fusion** (`readReplaces`, `mergeProfile` au contrat ;
  `_read_replaces`, `_apply_merge` dans `barehands_profile.py` ; parité testée
  cas par cas, codes compris) : la charge utile porte `replaces = {hands:
  {main: [clés]}, stages: [étapes]}` et **seulement** ces valeurs. Refus :
  forme ou clé/étape inconnue, doublon → `barehands_profile_replaces_invalid` ;
  demi-paire d'hystérésis → `barehands_profile_thresholds_incomplete` ; clé
  annoncée sans valeur, valeur non annoncée, étapes envoyées ≠ étapes annoncées
  → `barehands_profile_replaces_mismatch` ; rien d'annoncé →
  `barehands_profile_replaces_empty` ; paire fusionnée inversée →
  `barehands_profile_thresholds_invalid`. Un refus n'écrit rien. `tuning`
  absent **ou `null`** : gardé (round 3 — `null` effaçait les réglages
  acceptés) ; seul un objet les remplace. `updated_at` absent : gardé.
- **Écriture stricte des deux côtés** (round 3) : `mergeProfile` ne borne ni
  ne convertit — il refuse avec les codes de la route et dans le même ordre
  (valeurs hors bornes `barehands_profile_out_of_range`, non numériques,
  booléennes ou date en texte `barehands_profile_not_derived`, main ou
  `hands`/`stages` d'un autre type `barehands_profile_bad_payload`, état ou
  motif d'étape inconnu `barehands_profile_stage_unknown`, `tuning` hors
  bornes). Le rapport ne peut donc pas montrer un profil que le serveur
  refuserait. Bornes des mains : `PROFILE_HAND_BOUNDS`, miroir de
  `HAND_BOUNDS`.
- **Migration de l'ancien sens.** Sans `replaces`, la route garde l'ancien
  comportement (profil entier remplacé, clé absente = non mesurée) : c'est
  celui de l'acceptation d'un essai, qui envoie un profil complet
  (`persistProfile`), et d'un appelant d'avant cette Slice. Une calibration
  envoie toujours `replaces` depuis la Slice 09 adaptative. Aucun profil rangé
  n'est converti : la forme stockée ne change pas.
- **Le rapport** dit ce qui change et ce qui reste : « Sera enregistré », une
  ligne par valeur calibrante remplacée, « avant → après » (« valeur d'usine »
  s'il n'y en avait pas) ; « Conservé », les valeurs enregistrées que la
  séance ne touche pas. La phrase de fin : « Enregistrer ne remplace que ces
  mesures, le reste de votre profil est gardé ». Rien de calibrant mesuré : pas
  d'« Enregistrer » (inchangé). « Effacer le profil » reste la façon de tout
  remettre à l'usine.
- **`result()` du parcours** rend `payload` (ce qui part), `profile` (le
  profil fusionné, tel qu'il sera rangé) et `session` (tout ce que la séance
  seule a constaté, diagnostic jamais envoyé — l'ancienne charge utile).

### Décision 70 — un pincement primaire dans le vide ferme le menu contextuel (Slice 10)

**Le défaut.** Un clic gauche dans le vide ferme le menu contextuel ouvert
(écouteur `mousedown` de `control_center.html`), mais un pincement primaire
sans cible ne produisait **rien** : le moteur d'interaction n'ouvre pas de
capture sans cible, et la sortie DOM (`dom.emit`) sortait faute d'élément. Le
menu ouvert d'un clic droit à mains nues ne se refermait qu'à la souris ou au
clavier.

**La règle.**

- Le moteur d'interaction publie `INTERACTION.EMPTY_PRESS` (`empty_press`) à la
  **descente** d'un pincement **primaire** qui n'a aucune cible figée — comme
  la souris publie `mousedown` sur le fond. Pas de capture, pas de clic au
  relâchement, rien pour le secondaire (intention de clic droit).
- La page Bare Hands ne livre l'événement que si la décision du résolveur pour
  cette main, **sur la même image**, est `none` ou `out_of_reach`. Un refus
  pour **ambiguïté** (décision 49 : la main vise entre deux voisines) n'est pas
  du vide — fermer le menu dont on essaie d'atteindre une entrée serait la
  mauvaise réponse. Aucune zone de prise n'est élargie : c'est la décision
  même qui dessine l'aperçu.
- La livraison est un `CustomEvent` `EMPTY_PRESS_DOM_EVENT`
  (`jarvis:barehands-empty-press`, `{x, y, channel}`) sur `document`, jamais
  un `mousedown` synthétique : sous le point il n'y a rien d'actionnable, et
  un faux `mousedown` sur le fond de la scène y lancerait une sélection. Un
  écouteur qui lève est journalisé (`console.warn`) et n'arrête pas le suivi.
- Le Control Center traite l'événement par le **même chemin** que la souris
  (`dismissMenuOnPress`) : menu ouvert et point hors du menu → fermé sans
  rendre le focus ; point dans le menu (son en-tête) → rien ; rien d'ouvert →
  rien.
- Trace et enregistreur : `empty_press` rejoint `INTERACTIONS` (miroir
  `barehands_trace.INTERACTIONS`).

Tests : `tests/unit/test_barehands_empty_press_js.py` (moteur, vrai bloc
navigateur, extrait réel de la page).

### Décision 71 — `barehands_test` : le Tester à la voix, et les refus de porte qui voyagent (Slice 10)

**Le manque.** Le Tester (décisions 65 à 68) n'avait que son entrée de menu et
son bouton : « teste mes mains » n'avait pas d'outil. Et les parcours déjà
vocaux (`calibrate`, `tutorial`) perdaient la cause de leurs refus : la porte
disait « Bare Hands est éteint » à l'écran, le canal la rabattait sur
`barehands_flow_unconfirmed`, et le cerveau ne pouvait dire que « ça n'a pas
démarré ».

**La règle.**

- Commande `test` → outil `barehands_test` → `JarvisBarehands.benchmark()`,
  la porte même du bouton « Tester… » (`startBenchmark`). Parité complète avec
  `barehands_calibrate` : vocabulaire du domaine (`COMMANDS`), table de la page
  (`ENTRY_POINTS`), table des outils (`TOOL_COMMANDS`, garde de chargement),
  méta (`mcp_tool_meta.BAREHANDS`, non idempotent, `write`), sortie
  `BarehandsCommandResult`, ligne de la consigne du cerveau
  (`BRAIN_BAREHANDS_PROMPT`). Un succès veut dire que l'écran d'accueil est
  ouvert — aucun run ne démarre, aucun réglage ne change ; déjà ouvert =
  `duplicate`.
- **Les refus de porte voyagent** : un parcours qui rend `{ok:false, code,
  reason}` avec un code de `FLOW_GATE_CODES` (liste fermée, miroir JS ↔
  Python, tenue par test) produit un reçu `refused` sous **ce** code, avec la
  phrase de la page bornée à 200 caractères ; le serveur MCP y ajoute
  l'explication du domaine (`PAGE_CODE_EXPLANATIONS`). Tout autre code reste
  `barehands_flow_unconfirmed` — jamais recopié.
- Ce qui ne change pas : l'enveloppe du reçu, sa borne, les codes serveur,
  l'interrupteur hors de la table (le Tester ne rallume pas Bare Hands).
- **Bare Hands éteint, à la voix** : le **Control Center** refuse d'abord,
  `barehands_disabled` (409), avant toute attente et sans que la page soit
  consultée — c'est ce que le cerveau reçoit (QA de la Slice 10). Les codes
  d'extinction **de la page** (`barehands_benchmark_lifecycle_off`,
  `barehands_calibration_lifecycle_off`) ne se voient qu'aux boutons, ou à la
  voix pendant un désaccord passager entre la page et le serveur (page éteinte,
  serveur pas encore informé).

Tests : `test_barehands_commands_js.py` (porte, `duplicate`, codes recopiés ou
non), `test_barehands_command_channel.py` (vocabulaire, outil de bout en bout
par le vrai Control Center, explication).

### Décision 72 — la posture de réveil se relève sur la main de l'utilisateur (30/09/2026)

Retour utilisateur, pendant l'étape « Posture de réveil » : « c'est pas à moi de
me conformer à la posture de réveil […] c'est moi qui te montre ce que je fais
pour réveiller le truc ». Son C naturel (écart 0,511 paume, index sous 1,485,
trois autres doigts à 1,817 paume) échouait contre le C d'usine ; replier ses
doigts et élargir le repli (plafond 1,8, sous sa main) avaient été refusés.

- **L'étape `c_pose` relève, elle ne juge plus** (`deriveWakePosture`). Elle
  s'arme sur n'importe quelle main lisible et posée, et garde la médiane de six
  distances en paumes — écart pouce-index, portée de chacun des quatre doigts
  depuis le poignet, écart bout de l'index – bout du majeur — et **une**
  tolérance : trois écarts robustes de la distance la plus instable, bornée
  dans [`wakeToleranceMin` 0,15 ; `wakeToleranceMax` 0,3].
- **Trois refus, chacun avec sa phrase**, parce qu'ils casseraient ce que la
  posture doit servir : `pinch` / `secondary` (pouce à moins de
  `releaseRatio` + 0,04 de l'index ou du majeur : ce serait un clic), `rest`
  (plus de `wakeRestShareMax` = 10 % des images de la main au repos de l'étape 1
  tombent dans la posture : réveils intempestifs), `unstable` (la tenue a bougé
  au-delà du plafond de tolérance).
- **Le moteur** (`wakeTemplate`, options vivantes) : quand une posture apprise
  existe, `wakePostureScore` est son score — 1 au centre, 0,5 exactement à la
  tolérance sur le pire des six écarts, 0 à 1,5 fois — plafonné par les deux
  gardes de pincement. L'intention de pointer prend le maximum du score d'usine
  et de la posture apprise ; le **maintien** du viseur l'élargit (×1,6) et
  laisse le pouce se rapprocher et l'index se plier (chemin du pincement), mais
  pas l'inverse (main qui s'ouvre).
- **Le profil** porte `wakePosture` (fil : `wake_posture`), sept nombres bornés
  (`WAKE_POSTURE_BOUNDS`, miroir serveur testé) — ni image ni point de main :
  la décision 32 tient, et c'est pourquoi la « photo » demandée est une
  signature dérivée et non une image. Une calibration ne la remplace que si
  elle l'annonce (`replaces.wakePosture`) ; sinon elle la garde. Pendant la
  séance, la posture relevée passe par la couche `session` de
  `composeEffective` (les étapes suivantes se jouent déjà sur elle) et cède la
  place au profil à la sortie.

Preuve : `tests/fixtures/barehands_learned_wake_proof.cjs` (la main de
l'utilisateur reconstruite depuis une vraie main MediaPipe, rejouable contre
n'importe quelle version des modules) et
`tests/unit/test_barehands_learned_wake_posture.py`.

## 18. La main pilote Symphonia : cible de session et flux `barehands.remote` (contrat C4)

Tâche maestro-hands-welcome-open-pages, Slice 04 ; décision Humain D1 : la
caméra reste dans la fenêtre de Maestro, **Symphonia Desktop** reçoit la
position et les gestes de la main, dessine un curseur-main sur sa fenêtre
principale et y rejoue clic gauche, clic droit et glisser (le lecteur et le
rejeu sont la Slice 06, côté Symphonia `desktop/`). Fixtures partagées,
identiques à l'octet dans les deux dépôts : `tests/fixtures/barehands_remote/*.json`.

**Invariant de confiance (H5).** Le flux est la main de la personne, et rien
d'autre. Seule la page du Control Center écrit des images ; aucune route du
cerveau, du MCP `jarvis-barehands`, d'un agent ou du PA n'en écrit — le PA peut
activer ou mettre en veille Bare Hands (capacité `barehands`), jamais produire
un clic. Tenu deux fois : la route d'écriture exige ce que seul un navigateur
sur la page envoie (une `Origin` de la page, `Sec-Fetch-Site: same-origin`, en
plus du garde d'origine commun) — le cerveau, Core et le serveur MCP appellent
sans `Origin` et sont refusés `barehands_remote_writer_refused` (403) ; et un
test statique interdit à tout module Python autre que la route de nommer la
route d'écriture (`test_barehands_remote.py`).

### La cible de session

`control_center` (la main pilote cette page, comme avant) ou `symphonia` (la
main pilote la fenêtre principale de Symphonia Desktop). **Jamais un réglage
stocké** : une mémoire de page (`control_center_barehands_remote.js`), aucun
schéma de réglages ne bouge.

| Situation | Cible | `reason` |
|---|---|---|
| aucun lecteur du flux (`remote_consumer: false`) | `control_center` | `no_consumer` |
| un lecteur, pas de choix | `symphonia` | `default` |
| un lecteur, choix de la personne | son choix | `chosen` |
| un parcours ouvert (calibration, test : `openFlow()`) | `control_center` | `flow` |

Le choix se fait dans le contrôle **« La main pilote : Symphonia / Maestro »**,
surface produit dans toutes les éditions (§ 1 › *Bare Hands dans l'édition
produit*), montré seulement quand un lecteur est connecté et que Bare Hands tourne (ou
démarre) : un groupe de deux boutons (`aria-pressed`) en haut au centre, sous
la rangée du lanceur à 700 px et moins, rang 32 du registre des couches
(`docs/control-center-shell.md`). Pendant un parcours, les deux boutons sont
`aria-disabled` et une note dit pourquoi (« Pendant le test, la main pilote
Maestro ») ; le parcours fermé, la cible revient d'elle-même. Chaque changement
de cible se journalise avec sa raison (`barehands.remote_target`, chemin normal
compris).

**Cible `symphonia` : la couche DOM de la page est coupée.** Le contrôleur ne
parle plus à `createInteraction` mais à l'interaction **routée**
(`Core.createInteractionRoute`) : coupée, elle ne transmet ni survol (donc
aucun `elementFromPoint`), ni résolution de cible, ni capture, ni clic, ni
événement synthétique ; couper vide la couche DOM une fois (ce qui était tenu
est annulé, jamais relâché). Le suivi, le pincement et l'intention de pointer,
eux, tournent comme avant : ce n'est pas la main qui s'arrête, c'est la page qui
cesse d'en être la cible. La surimpression (le jeton) et le son du pincement
restent : ils sont le retour de la caméra, dans la fenêtre de Maestro. Surface :
`JarvisBarehands.remote` = `route(cut)`, `frames(fn)` (le lecteur des images
d'interaction), `status(fn)` (le lecteur du bloc `barehands` de `/api/status`).

### Une image

```
{schema:"barehands.remote", schema_version:1, epoch, seq, at, lifecycle, target, hands[], events[]}
```

- `epoch` (neuve à chaque démarrage du Control Center, `bhr_` + 12 hexa),
  `seq` (strictement croissant dans l'époque), `at` (ms Unix de publication)
  sont posés par **le serveur**, jamais par la page.
- `lifecycle` ∈ `off | starting | sleep | active | error` ; `target` ∈
  `symphonia | control_center`.
- `hands[]` (au plus 2) : `{slot, shown, x, y, pressed, secondary_pressed,
  progress}`. `x`, `y` ∈ [0, 1] : le **point visé** (le jeton : l'index, ou
  l'ancre reportée pendant un pincement — jamais la paume) divisé par la taille
  de la fenêtre. Le jeton est en pixels d'une fenêtre qui *est* le cadre de
  travail de la main (après miroir et marge, `toScreen`) : la même main donne la
  même image quelle que soit la taille de la fenêtre de Maestro (testé à
  640 × 360, 1280 × 720 et 1920 × 1080). Quatre décimales. `shown` = l'intention
  de pointer (décision 46) ; `pressed` / `secondary_pressed` = contact tenu par
  le moteur d'intention sur chaque canal ; `progress` = l'avancée du pincement
  primaire.
- `events[]` (au plus 16) : `{phase: down|move|up|cancel, channel:
  primary|secondary, slot, x, y, intent: undecided|click|drag, t}` — les
  événements du moteur de pincement (§ 5), `approach` exclu, `t` en ms Unix
  (`performance.timeOrigin` + l'horloge du moteur). Le point d'un événement est
  le point visé de sa main (le même que `hands[]`) : le curseur et ce qu'il
  tient ne se décollent pas. **Règle d'appariement** : un `move`, un `up` ou un
  `cancel` ne part que si son `down` est parti (fenêtre de taille nulle, cible
  ou cycle de vie changés entre-temps : rien) — Desktop ne voit jamais un
  relâchement sans appui. Un `cancel` porte le dernier point visé de sa main.

### Publication (page → serveur)

`POST /api/barehands/remote/frames`, corps `{"frames": [...]}` (1 à 60 images,
validées tout ou rien par `jarvis/domain/barehands_remote.py` : une image fausse
refuse le lot, `barehands_remote_frame_invalid` / `…_batch_invalid` /
`…_batch_too_large`). Réponse `{ok, accepted, epoch, seq, remote_consumer}` :
la page apprend ainsi le lecteur sans attendre le battement.

- **Au plus 60 images par seconde**, fenêtre glissante à l'envoi : au-delà, une
  image au même état se fond dans la dernière en attente (mains remplacées,
  événements ajoutés — jamais un appui perdu). Un lot n'emporte jamais plus que
  la place qui reste. Une requête à la fois ; les images sans événement
  attendent le lot (50 ms), un appui, un relâchement ou un changement d'état
  part tout de suite.
- Les images de la main ne partent que si un lecteur écoute. Les **images
  d'état** (cycle de vie, cible) partent toujours, pour que la dernière image
  du serveur dise l'état courant — sauf d'une page où Bare Hands n'a jamais
  tourné : deux pages du même Control Center peuvent être ouvertes, et les
  « off » d'un onglet oublié se mêleraient au flux de la page dont la main
  pilote (constaté pendant l'essai réel de la Slice).
- File bornée (60 images ; les plus anciennes sans événement partent les
  premières) ; panne de transport : recul 250 ms → 5 s, la file est gardée ;
  lot refusé (4xx) : jamais renvoyé, la cause du serveur journalisée en
  `error` (donc dans Error Logs par `/api/barehands/failures`).

### Lecture (Desktop → serveur)

`GET /api/barehands/remote/stream`, `text/event-stream` : la dernière image à
la connexion (l'état courant), puis chaque image neuve, une par `data:` (une
ligne JSON compacte, ≤ 8 KiB ; au plus 477 octets mesurés sur 880 images
réelles, une main et un événement), `: keepalive` toutes les 5 s sans image. Boucle locale sans
`Origin`, comme `GET /api/maestro/activity` (`READ_GUARDED_ROUTES` : Host et
Origin de boucle locale, jamais `cross-site`). Un lecteur lent ne retient
personne : il relit un anneau de 240 images depuis son dernier `seq`, et s'il
est tombé derrière, il saute à la plus ancienne gardée. Le nombre de lecteurs
est publié dans `/api/status` (`barehands.remote_consumer`). L'arrêt du
Control Center ferme chaque flux. Journal (`barehands.remote.*`) :
`reader_connected` / `reader_disconnected` (`readers`, `sent`, `reason`,
`duration_ms`), `first_frame` (une fois par époque), `frames_refused` (le
premier refus puis un sur 200).

Les règles de rejeu (clic gauche au point du `down`, clic droit au `up`
secondaire, glisser, relâcher tout bouton tenu quand le flux s'arrête, que la
cible quitte `symphonia` ou que le cycle de vie quitte `active`) appartiennent
au lecteur : contrat C4, Slice 06.

**Un démarrage en vol se partage.** `controller.enable()` rend le démarrage en
cours à qui le demande pendant `starting` (la promesse est posée avant que le
démarrage ne publie quoi que ce soit), et `activate()` réveille dès qu'il a
tenu : la capacité `barehands` du PA allume l'interrupteur maître puis demande
`activate`, et la page voit souvent les deux pendant le même démarrage.

Code : `jarvis/runtime/control_center_barehands_remote.js` (cible, images,
publication, contrôle), `Core.createInteractionRoute`
(`control_center_barehands.js`), `jarvis/domain/barehands_remote.py`
(vocabulaire, validation, enveloppe), `jarvis/runtime/barehands_remote.py`
(époque, anneau, SSE, lecteurs). Tests : `tests/unit/test_barehands_remote.py`,
`tests/unit/test_barehands_remote_js.py` (le vrai contrôleur devant une main
synthétique : clic gauche, clic droit, glisser, page jamais touchée en cible
`symphonia`).

## Ce qui est implémenté, et ce qui ne l'est pas

La Slice 01 n'a apporté aucun moteur : elle a fixé les noms — et, à sa reprise,
la règle qui les tient : un refus codé plutôt qu'un défaut plausible.

La Slice 02 implémente le premier : le cycle de vie `OFF`/`SLEEP`/`ACTIVE`
(+ `ERROR`) et le réveil par la posture en C, dans
`jarvis/runtime/control_center_barehands.js` — `cPoseScore`,
`createWakeDetector`, `createController` — couverts par
`tests/unit/test_barehands_lifecycle_js.py`.

Le C (`cPoseScore`) se lit sur deux mesures, toutes deux rapportées à la
paume donc indépendantes de la distance à la caméra : l'écart pouce-index, et
la portée de l'index depuis le poignet — celle qui écarte le poing, dont
l'écart pouce-index tomberait par hasard dans la bande. La posture que la
veille **tient** (`wakePostureScore`, décision 46) compose ce C d'un troisième
témoin : le repli des trois autres doigts (`otherFingersFolded`), qui dit que
le pouce et l'index travaillent **seuls**. La bande publiée du C ci-dessous ne
change pas ; le repli se compose par-dessus.

**Preuve sur de vraies mains** (correctif de l'Humain 89388a0, réconcilié
avec la décision 46 à la fusion du 28/09). Passée au vrai MediaPipe, une paume
grande ouverte photographiée marquait **1,000** — le maximum — au C seul :
écart 0,613 paume, en plein milieu de la bande, index tendu à 1,725. La
géométrie du C ne disait rien des autres doigts, donc **une main simplement
ouverte devant la caméra était un C** et réveillait d'elle-même au bout d'une
seconde. C'est le déclenchement intempestif signalé trois fois de suite, et
aucune main synthétique du dépôt ne l'avait jamais reproduit — c'est ce défaut
qui a fait naître `tests/unit/test_barehands_real_hands_js.py` et son jeu de
dix-sept mains photographiées (`tests/fixtures/barehands_real_hands.v1.json`,
produit par `runtime/handproof/`). Sur ce jeu la séparation est franche et sans
recouvrement, quel que soit le témoin lu : portée du **majeur** 0,66 à 1,08
paume main en visée ou fermée, 1,71 à 2,02 main ouverte ou « OK » ; **plus
loin des trois bouts** (le témoin canonique) au plus 1,23 paume main fermée, au
moins 1,71 main ouverte — la rampe `pointingFoldStartPalms` (1,45) →
`pointingFoldEndPalms` (1,6) tombe dans l'intervalle vide. Ce n'est **pas**
exiger « un C avec la main » : les trois doigts ne dessinent rien, on demande
seulement qu'ils soient hors du chemin, ce qu'ils font d'eux-mêmes dès qu'on
forme une pince.

### Le pointeur ne se montre que pendant la visée

RÈGLE ZÉRO a une contrepartie que la Slice 02 n'avait pas vue : montrer « je te
vois » en permanence, c'est promener à l'écran un point que personne n'a
demandé. L'utilisateur : « je vois le tracker Bare Hands qui se balade partout,
c'est super dérangeant ». La règle est la même dans les deux états — l'anneau
du C en veille, le jeton en interaction — et **un seul mécanisme** la tient :
l'intention de pointer de la décision 46 (`pointingPostureScore`,
`createPointingIntent`, une machine pour la veille, une pour l'interaction).
Le correctif 89388a0 l'avait écrite en parallèle, sur l'ancien code, sous la
forme d'un portillon propre (`aimScore`, `createAimGate`) ; la fusion du 28/09
a gardé la machine et y a reporté ce que le portillon apportait :

- **la visée commence avant le C** : « quand je commence à rapprocher mon
  pouce et mon index ». La posture de visée n'a **aucune borne basse** d'écart
  (du rapprochement au contact, c'est la même visée) et une seule borne haute,
  `aimGapMax` (1,2 paume — zéro du score ; pleine jusqu'à 0,96, 0,5 à 1,08, la
  plage s'adoucissant sur `wakeSoft` comme celles du C). Le seuil d'apparition
  est donc franchement plus tolérant que celui du clic (`pressRatio`, 0,28) —
  « apparaître tôt, cliquer seulement au pincement franc ». `aimGapMax` ne peut
  pas passer sous `wakeGapMax` — refus à la construction : une visée plus
  étroite que la posture de réveil cacherait le C au moment même où il compte.
  Comme `wakeGapMax`, c'est une borne de géométrie, pas une clé d'essai ;
- **le répit pendant la fermeture de la pince** : en refermant la pince
  l'index se courbe et sa portée sort de la bande **avant** que le contact ne
  s'ouvre — mesuré à 1,203 paume sur une vraie main. Sans répit le pointeur
  clignerait au moment du clic. Le `aimGraceMs` (400 ms) du correctif est
  `pointingExitMs` (300 ms, clé d'essai) : une intention établie survit à une
  posture perdue ce temps-là, puis l'approche du contact (`pinching`) l'engage.
  Un contact tenu ou une capture vaut visée par lui-même (engagement), sinon un
  glissement long ferait disparaître ce qu'il déplace.

Ce qui se tait est l'**effet**, jamais la mesure : le traqueur et les moteurs
sémantiques continuent de voir toutes les mains — ce sont des machines à
états, et les affamer corromprait leur hystérésis. La surimpression reçoit
toutes les mains (la pastille les compte, la lecture de diagnostic les liste
avec `vise <état>`) mais ne **dessine** que celles qui pointent
(`token.shown`) ; le survol n'allume un bord de fenêtre que pour elles
(`token.pointing`). Un contour ou un clic sans pointeur visible serait une
action sans auteur à l'écran, exactement ce que RÈGLE ZÉRO refuse.

Quatre défauts du moteur décrivent les deux mesures du C : `wakeGapMin`
(0,46 — au-dessus du relâchement du pincement, pour qu'un pincement en cours ne
réveille jamais), `wakeGapMax` (0,85 — au-delà, main ouverte), `wakeIndexMin`
(1,35 paume) et `wakeSoft` (0,2). Le repli en ajoute deux, clés d'essai
(`pointingFoldStartPalms`, `pointingFoldEndPalms`). **Ce ne sont pas les seuils
de réveil** : ce sont les points où le score atteint zéro. Les plages
s'adoucissent, et il faut tenir `wakeScore` (0,5) pour que la posture compte.
La bande qui **soutient réellement un maintien** est donc plus étroite :

| Mesure | Bande effective | Zéro du score | Formule |
|---|---|---|---|
| écart pouce-index | **0,499 à 0,811 paume** | 0,46 à 0,85 | `wakeGapMin + s·wakeScore` … `wakeGapMax − s·wakeScore` |
| portée de l'index | **≥ 1,485 paume** | 1,35 | `wakeIndexMin · (1 + wakeSoft·wakeScore)` |
| plus loin des trois autres bouts (repli, `wakePostureScore`) | **≤ 1,525 paume** | 1,6 | `pointingFoldEndPalms − (pointingFoldEndPalms − pointingFoldStartPalms)·wakeScore` |

avec `s = (wakeGapMax − wakeGapMin) · wakeSoft = 0,078`. C'est cette bande que
la **Slice 08** calibre : citer 1,35 pour la portée se trompe de 10 % sur le
nombre à mesurer. Un balayage la recalcule et la compare à ce tableau
(`test_the_band_that_actually_sustains_a_hold_is_the_one_documented`) ; changer
un des quatre défauts sans reporter la bande ici fait tomber ce test.

La Slice 03 implante le deuxième moteur : l'identité de main persistante, le
filtrage adaptatif et les traits de mouvement (§3 bis), dans le même fichier
— `createHandTrackManager`, `createPointerFilter`, `createStillness`,
`handQuality`, `createHandTracker` réécrit — couverts par
`tests/unit/test_barehands_tracking_js.py`. Elle **ferme l'approximation de la
décision 7** que la Slice 02 avait dû laisser ouverte : « une main
exploitable » se lit enfin sur une qualité mesurée plutôt que sur la
présence d'un jeton. Aucun module de page n'est ajouté, donc l'ordre
d'insertion (« Insertion dans la page ») est inchangé.

La Slice 04 implante les deux moteurs sémantiques (§4, §5) dans le même
fichier — `handPosture`, `createGestureEngine`, `createPinchChannel`,
`createPinchIntentEngine`, plus `pinchRatioFor` et l'hystérésis partagée
`createContactState` — couverts par `tests/unit/test_barehands_gestures_js.py`.
Elle ne dessine rien et ne lie rien : la Slice 05 possède le retour visuel
(décision 23) et la Slice 06 les actions. Le contrôleur ne les fait tourner
qu'en ACTIVE, le budget d'images de la veille étant un acquis mesuré de la
Slice 02. Aucun module de page n'est ajouté, donc l'ordre d'insertion est
inchangé.

La Slice 05 implante la résolution de cible et le retour visuel de visée
(§6, décisions 3, 8, 9, 16, 23, 24). Elle est en **deux moitiés, et c'est le
sujet** : la géométrie et l'hystérésis sont pures et vivent dans
`JarvisBarehandsCore.createTargetResolver` (`control_center_barehands.js`), où
node les teste sans DOM ; la lecture de l'arbre et le dessin vivent dans un
**module de page à part**, `control_center_barehands_target.js`
(`window.JarvisBarehandsTarget`). C'est la première Slice à ajouter un module,
donc la première à faire compter l'ordre d'insertion (constat F3 de la
Slice 00) : il se place après les contrats, qu'il lit, et avant le pointeur,
qui le lit.

Deux raisons de le séparer du pointeur plutôt que de l'y fondre : il **lit la
page entière** (nœuds de scène, boutons, onglets, champs), ce qui n'est pas une
responsabilité du suivi des mains ; et son coût — un `querySelectorAll` et un
rectangle par candidate — n'est jamais payé par une session au repos. C'est la
décision produit qui paie la performance : sous intention (décision 3) le
balayage est refait à chaque image ; en survol (décision 3 bis) il est
échantillonné à 90 ms et seul le filtrage par point suit la main. D'où la
séparation de `survey()` (la lecture d'arbre) et de `near(liste, point, portée)`
(l'arithmétique), `collect(point, portée)` restant leur composition.

Elle apporte aussi le constat F4 de la Slice 00, corrigé : `.sc-node` était
**absent** du sélecteur de survol historique, donc une étoile de la scène était
cliquable sans n'avoir jamais été surlignée. Elle est ici la candidate la plus
intéressante de toutes, puisque c'est la seule qui ait des zones. Couverte par
`tests/unit/test_barehands_target_js.py`. Trois constantes nouvelles dans
`DEFAULTS` (`targetZonePx`, `targetZoneHoldPx`, `targetZoneMaxRatio`), chacune
avec son invariant refusé à la construction.

La Slice 06 implante le moteur de captures (§7) : `createInteractionEngine` dans
le bloc pur, la sortie de compatibilité DOM et l'adaptateur de scène dans le bloc
navigateur, la couture `window.JarvisScene.frames` dans la page de scène, et
`resizeBySides` / `manipulateBox` / `rebaseManipulation` dans
`control_center_scene_interact.js` — la géométrie existante étendue, pas une
seconde. Couverte par `tests/unit/test_barehands_interaction_js.py`. Aucun module
de page n'est ajouté ; une dépendance de chargement l'est (voir « Insertion dans
la page »). Aucune constante nouvelle dans `DEFAULTS`.

La Slice 07 implante les outils et les réglages (§8, §9, décisions 24 et 25) :
`TOOL_CAPABILITY` / `SERVED_CAPABILITIES` / `describeTools` / `SETTINGS_BOUNDS`
/ `SETTINGS_WIRE_KEYS` / `fromServerState` dans le contrat ; `setTool` et la
porte outil/cible dans `createInteractionEngine` ; `controller.configure` et la
septième paire dangereuse dans le contrôleur ; la palette, les réglages et la
lecture de diagnostic dans le bloc navigateur ; et les neuf réglages dans
`jarvis/runtime/barehands_test_mode.py` (schéma v2, `load` tolérant, `apply`
strict). Couverte par `tests/unit/test_barehands_tools_settings_js.py`. **Aucun
module de page ajouté** — le constat F3 ne s'applique pas, l'ordre
`contracts → target → barehands → scene page` est intact — et **aucune
constante nouvelle dans `DEFAULTS`** : les deux nombres que les réglages
déplacent (`sleepTimeoutMs`, et `clickSlopPx`/`dragSlopPx` par `sensitivity`)
existaient déjà.

La Slice 08 implante la calibration (§ 10, § 11, décisions 26 à 32) :
`control_center_barehands_calibration.js` — **un module de page ajouté**, donc
l'ordre d'insertion a changé (voir « Insertion dans la page ») —,
`jarvis/runtime/barehands_profile.py` avec ses trois routes,
`JarvisBarehands.calibrate()` / `.profile()` / `.calibration()`, la couture
`deps.onMeasure` du contrôleur, les seuils par main dans
`createPinchIntentEngine`, et le profil en **version 2**. Couverte par
`tests/unit/test_barehands_calibration_js.py` et
`tests/unit/test_barehands_profile.py`. Aucune constante nouvelle dans
`DEFAULTS` du moteur : les nombres du parcours vivent dans les siens, et les
deux tolérances qu'il déplace existaient déjà.

`window.JarvisBarehands.calibrate()` est **branché** : la voix et le bouton
passent par la même porte, et le canal de la Slice 12 n'a pas changé d'une
ligne pour ça — c'était la promesse de sa table.

> **Périmé depuis la Slice 07B pour tout ce qui concerne le tutoriel** : le
> module et son fichier de tests ont été supprimés, et la commande est devenue
> un alias déprécié vers la calibration (§ 13). Le paragraphe est gardé comme
> trace de ce qui a existé.

La Slice 09 implante le tutoriel et les deux dernières portes de la voix
(§ 13, décisions 6 et 26) : `control_center_barehands_tutorial.js` — **un
module de page ajouté**, donc l'ordre d'insertion a changé (voir « Insertion
dans la page ») —, `JarvisBarehands.tutorial()` / `.exitOverlay()` /
`.tutorialState()` / `.voice`, la section Tutoriel et la ligne « dernière
commande vocale » de l'onglet Expérimental, et deux ajouts ailleurs : la coque
**refuse** un statut de rapport qu'elle ne sait pas dessiner (§ 13), et le
canal de la Slice 12 **remet son reçu** à la page (`deps.onReceipt`,
`channel.last()`) sans que `state().last` change de forme. Couverte par
`tests/unit/test_barehands_tutorial_js.py`. Aucune constante nouvelle dans
`DEFAULTS` du moteur : le tutoriel n'en règle aucun, il en parle.

`window.JarvisBarehands.tutorial()` et `.exitOverlay()` sont **branchés** : les
cinq commandes du § 12 ont désormais leur point d'entrée, et le canal n'a
changé que pour *donner* son reçu à l'écran — jamais pour router une commande.
`tutorialSeen` est **lu** pour la première fois (§ 13).

La Slice 10 implante les diagnostics enregistrés (§ 14, architecture § 12,
décision 32) : `control_center_barehands_recorder.js` — **un module de page
ajouté**, donc l'ordre d'insertion a changé (voir « Insertion dans la page ») —,
`JarvisBarehands.record` (`start` / `stop` / `state`), le rejeu hors ligne
`python -m jarvis barehands-replay` (`jarvis/runtime/barehands_replay.py`), les
mesures et le banc d'essai. Couverte par
`tests/unit/test_barehands_recorder_js.py` et `tests/unit/test_barehands_trace.py`.

**Une trace ne contient que des scalaires dérivés** : jamais une image, jamais
un point de repère, jamais un identifiant de machine (§ 14). C'est la même
promesse que le profil de calibration, tenue par le même moyen — ce qui sort de
la caméra est réduit avant d'être écrit, et rien ne remonte la pente.

La Slice 12 implante le canal de commandes du cerveau (§ 12, décision 6) :
`jarvis/domain/barehands_command.py` (vocabulaire, bornes, codes),
`jarvis/runtime/barehands_commands.py` (le courtier, calqué sur
`jarvis/core/scene_capture.py`), trois routes sur `/api/barehands/commands`,
`jarvis/runtime/barehands_mcp.py` (serveur stdio `jarvis-barehands`, cinq
outils) et `jarvis/runtime/control_center_barehands_commands.js` — **un module
de page ajouté**, donc l'ordre d'insertion a changé (voir « Insertion dans la
page »). Couverte par `tests/unit/test_barehands_command_channel.py` et
`tests/unit/test_barehands_commands_js.py`. Aucune constante nouvelle dans
`DEFAULTS` : le canal ne règle rien, il transporte.

`window.JarvisBarehands.activate()` / `.sleep()` / `.lifecycle()` sont
désormais **branchés** : la voix et le bouton passent par le même `setAwake`.
`.settings(patch)` et `.tool(name)` restent **hors** du canal tant que leur
succès n'est pas vérifiable (§ 12) ; `.captures()` / `.interactions()` /
`.diagnostics()` sont ce que la Slice 10 lira.


---

## Ce que l'affinage d'UI a changé, et ce qu'il a fermé

Le registre ci-dessus raconte **Bare Hands V1**, livré et fusionné dans `main`.
Ce qui suit raconte la tâche d'**affinage d'UI et de calibration** qui s'est
posée dessus. Les deux tâches numérotent leurs Slices à partir de 1, donc
« Slice 08 » ne désigne pas la même chose dans les deux moitiés : la Slice 08 de
V1 est la calibration, la Slice 08 de l'affinage est l'intégration. Les Slices
de cette moitié-ci sont nommées « affinage » quand la confusion est possible.

L'affinage n'ouvre **aucune sémantique d'interaction** : les captures, les
gestes, le suivi, le canal de commandes et le profil sont ceux de V1, et aucun
outil n'est entré dans la palette. Ce qui change est l'**architecture d'accès**
— où l'on allume, où l'on choisit un outil, où l'on obtient de l'aide — et
l'**UX de la calibration**.

**La hiérarchie finale de l'interface**, en quatre surfaces et pas une de plus :

| Surface | Ce qu'on y fait | Où |
|---|---|---|
| Contrôle de cycle de vie | allumer, endormir, activer, éteindre | roue › **Sélection** (Souris / Bare Hands, Veille) ; roue masquée : contrôle autonome à **icône de main**, en haut à gauche, hors du dock |
| Palette d'outils | choisir Pointeur / Main / Sélection, en un clic | bande verticale **fixe** au bord gauche, sous la main |
| Actions rapides | Réglages, Calibration, Aide · Gestes, Diagnostic | **clic droit** sur le contrôle de cycle de vie |
| Réglages | configurer — et rien d'autre | onglet Expérimental, ouvert depuis les actions rapides |

La règle qui les sépare est la décision 14 : l'onglet est de la
**configuration**, pas un tableau de bord d'interaction. Trois blocs en sont
sortis et ne doivent pas y revenir — l'interrupteur et le bandeau de cycle de
vie (deux commandes pour un même état se contredisent le jour où l'une des deux
ne se rafraîchit pas), les **outils** (une palette atteignable en pleine
session, ce qu'un modal n'est pas), et le **tutoriel** (§ 13).

La Slice 01 (affinage) implante le contrôle de cycle de vie et la **couture de
diffusion** `openLifecycleSeam` / `closeLifecycleSeam` / `lifecycleSeamNames`,
modelée sur `openMeasureSeam` qui existait déjà juste à côté. C'est du travail
**neuf**, pas du recâblage : avant elle, aucune souscription au cycle de vie
n'existait, et le panneau n'était repeint que par des appels impératifs depuis
l'intérieur du module. Un bouton vivant hors du modal n'avait donc rien à quoi
se lier. Couverte par `tests/unit/test_barehands_hud_js.py`.
`control_center_barehands_hud.js` — **un module de page ajouté**.

La Slice 02 (affinage) sort les quatre destinations dans le **menu du clic
droit** et rend les réglages à leur métier. Les sections que le menu sait viser
sont nommées une seule fois, dans `SECTION` ; un identifiant renommé dans le
HTML ferait donc tomber un test plutôt que de laisser un raccourci muet.

La Slice 03 (affinage) implante la **palette d'outils** du bord gauche et la
couture `openToolSeam`. Elle n'est **pas** fondue dans la couture de cycle de
vie : le contrat range l'outil sous les réglages (§ 8), le canal de commandes
refuse de router `tool` à côté des transitions, et les fondre ferait passer
« l'outil a changé » pour un événement de cycle de vie. Deux faits, deux
propriétaires. Couverte par `tests/unit/test_barehands_palette_js.py`.

La Slice 04 (affinage) implante la **carte d'aide** et la **carte de
diagnostic** (§ 16), et sort le vocabulaire graphique des mains dans
`control_center_barehands_hand_art.js` (§ 15) — **un module de page ajouté**,
inséré après les contrats et **avant** la calibration, précisément pour que la
calibration puisse le lire. Elle supprime le bloc « Gestes » des réglages, dont
deux phrases étaient devenues fausses ; les quatre phrases **vraies** qui sont
parties avec lui ont été replacées par la Slice 08 (§ 16). Couverte par
`tests/unit/test_barehands_cards_js.py` et
`tests/unit/test_barehands_hand_art_js.py`.

Les Slices 05 à 07 (affinage) refondent la **calibration** en un mode
plein-cadre : coque plein écran à cinq régions (§ 10), phases
`INTRO` / `ARMED` / `RUNNING` / `RESULT` qui laissent **lire avant de mesurer**,
sept écrans, et une étape de fenêtre qui manipule un **vrai** cadre par
`JarvisScene.frames.*` — ou se marque `skipped` avec une raison nommée quand la
scène est éteinte, plutôt que d'inventer un cadre plausible (divergence D4 de la
readiness, et la règle fondatrice du § 1 : un refus codé plutôt qu'un défaut
plausible).

La Slice 07B (affinage) **retire le tutoriel** : le module et son fichier de
tests sont supprimés, la commande devient un **alias déprécié** vers la
calibration, et `tutorial_seen` reste un champ de compatibilité que plus
personne n'écrit (§ 13, `docs/legacy/barehands-tutorial-retirement.md`).

La Slice 08 (affinage) **ferme la tâche** : elle replace les quatre phrases
vraies (§ 16), sépare les deux causes qui partageaient
`barehands_calibration_disabled` (§ 10), remet ce registre en ordre narratif, et
prouve la migration — un profil v1 et un bloc de réglages d'une version
antérieure survivent à tout ce qui précède.

**Ce qui reste à venir : rien pour Bare Hands.** Les quatorze Slices de V1 et
les huit de l'affinage sont livrées. Les dettes encore ouvertes ne sont pas des
Slices manquantes mais des arbitrages : la divergence délibérée de
`control_center_scene_page.js` — une souris glisse toute la sélection, une main
nue ne porte que l'objet nommé — attend un arbitrage humain, et quatre Issues de
la tâche V1 restent ouvertes sous `tasks/jarvis-bare-hands-v1/Issues/`.

**Ce que la machine ne valide pas, et ne peut pas valider.** `node` ne peut pas
pousser le contrôleur au-delà de `starting` : `createLandmarker` importe le
bundle MediaPipe et il n'y a pas de caméra, donc `enable()` finit toujours en
`camera_unsupported`. Les présentations `sleep` et `active` n'ont **jamais** été
rendues contre un contrôleur vivant, et tout critère visuel de l'affinage — « l'outil
actif est immédiatement évident », « la calibration se lit comme un mode Jarvis
plein écran », « la main schématique est assez simple », « la pratique de
fenêtre ressemble à la vraie interaction » — est **argumenté et testé
structurellement, jamais constaté à l'œil**. La liste de ce qui doit passer
devant une vraie webcam est tenue à part, avec les vérifications par Slice.

---

## Ce que la calibration adaptative ajoute

La tâche `jarvis-bare-hands-adaptive-calibration-benchmark` part de `main`
après l'affinage ; ses Slices se numérotent encore à partir de 1 et sont dites
« adaptative » quand la confusion est possible.

La Slice 01 (adaptative) fixe les contrats du § 17 — télémétrie de séance,
épisode de pincement, exemples négatifs, retour utilisateur, preuve /
hypothèse / issue d'essai, patch d'essai, banc d'essai, rétention — dans le
§ 12 du contrat et le § 2 bis de l'enregistreur, couverts par
`tests/unit/test_barehands_adaptive_contracts_js.py`. **Aucune conduite ne
change**, aucun module de page n'est ajouté (l'ordre d'insertion est intact) et
aucune constante n'entre dans `DEFAULTS`. Elle corrige trois dérives (READINESS
D5) : `releaseDeltaRatio` documenté au § 5, la plage réelle de
`travelSlopNorm` (0,002 – 0,014) au § 10, et l'aide MCP de `sensitivity`
(`settings_mcp.py`), qui disait « facteur de déplacement du pointeur » pour un
réglage qui divise les tolérances clic/glissement.

La Slice 02 (adaptative) découpe les pincements en **épisodes** et dérive les
seuils des épisodes plutôt que de toutes les images (décisions 43 à 45) : un
clic vif calibre maintenant comme un pincement appuyé. Les latences d'appui et
de relâchement se mesurent en rejouant le **vrai** canal du moteur, avec les
options de la main (`channelOptionsFor`, lu par la page via
`controller.pinchChannelOptions`), et se rangent dans la séance par les formes
du § 17. La conduite ordinaire du moteur ne change pas ; seule la calibration
change, et le profil garde sa forme v2.

La Slice 03 (adaptative) sépare **suivre**, **vouloir pointer** et **montrer un
curseur** (décision 46) : une main suivie sans intention ne dessine plus rien
— ni jeton en interaction, ni anneau en veille —, alors que le suivi, les
pincements, les gestes et les captures continuent de la lire. Elle ajoute
l'exercice « Bouger sans cliquer » (décision 47), qui compte en taux par minute
d'exposition les faux appuis, faux clics droits, réveils, cibles et curseurs
non voulus. Cinq clés d'essai `pointing*` rejoignent la décision 39 ; `STAGE`
gagne deux étapes en fin de vocabulaire, le profil reste en v2.

La Slice 04 (adaptative) donne à la calibration un **profil d'essai**
(décision 48) : une seule composition enregistré ⊕ essai → moteur,
`JarvisBarehands.trial` (appliquer, relire, défaire, accepter), le profil en
**v3** (`tuning`, valeurs acceptées ; v2 converti sans perte), `jitterPx` et
`reachNorm` qui ne calibrent plus, clic et glissement indépendants et bornés, et
un correctif de conduite : les seuils calibrés par main atteignent enfin le
moteur.

La Slice 06 (adaptative) ajoute l'**agent de calibration** (décisions 50 à
55) : le cerveau en mode calibration pendant une séance déclarée par la page,
neuf outils `calibration_*` refusés hors séance, un canal de commandes étendu
(charge utile et reçu structuré bornés, fermés), des preuves chiffrées par le
code, une confiance qui ne bouge que par une issue résolue, un accord de
l'utilisateur vérifié avant tout rangement, et des commandes de repli dans la
coque.

La Slice 05 (adaptative) étend la **présélection** (décision 49) : sous une
intention de pointer, toute cible actionnable — étoiles comprises, sans
qu'aucune devienne une zone de manipulation — se montre avant le pincement, et
la descente fige la cible montrée (une seule décision). L'assistance est bornée
par l'ambiguïté entre voisines et tenue par une hystérésis de sélection ; trois
clés d'essai de plus (`targetSwitchPx`, `targetAmbiguityMax`, `targetHoldRatio`). L'étape de visée
joue des étoiles petites, voisines et mobiles et range les erreurs de
sélection dans une ligne de mesures du contrat.

La Slice 07 (adaptative) fait de la calibration un **diagnostic guidé**
(décisions 56 à 59) : après chaque mesure, une **revue** qui n'avance jamais
seule — ce qui a été mesuré en clair (chaque nombre tiré du jeu de mesures),
l'explication de l'assistant, et Refaire / Ajuster / Valider l'étape / Passer
(avec une raison rangée) / Quitter, mêmes portes pour la voix ; deux
exercices de plus (« Tenir puis relâcher », « 6C · Déposer ») ; une seule
horloge de séance ; plus de veille pendant la calibration ; un rapport qui dit
ce qui sera enregistré, avec Enregistrer / Quitter sans enregistrer.

La Slice 08 (adaptative) construit le **banc d'essai** sans interface
(décisions 60 à 64) : un plan tiré d'une graine en dispositions équivalentes
mais différentes (classe `bh-bench-1`), un déroulé qui lit le vrai moteur
(résolveur, constat de sélection, moteur de captures sur le cadre
d'entraînement, segmenteur d'épisodes) et ne peut rien écrire, un score par
dimension et un global plafonné par la dimension la plus faible, un avant/après
avec un rééchantillonnage à graine et des verdicts prudents (0 % de faux
verdicts mesuré sur l'utilisateur réaliste de référence), et des résumés
rangés côté serveur (20 au plus). L'écran « Tester » est la Slice 09.

La Slice 09 (adaptative) ouvre l'écran **« Tester »** (décisions 65 à 68) :
« Tester… » à côté de « Calibrer… » (menu du clic droit, section Test de
l'onglet), un test plein cadre d'environ deux minutes sur la coque de la
calibration mais avec sa propre machine d'écrans (accueil, consignes,
exercices, pause, résultats, avant/après, historique), le déroulé de la
Slice 08 nourri par la couture de mesure et dessiné tel quel (étoiles,
leurres, fenêtre et destination à la tolérance de la classe, point visé,
présélection), le moteur tenu éveillé le temps du run seulement, un rapport par
dimension (global secondaire, `null` nommé), un lien de chaque dimension faible
vers son exercice de calibration, des résumés rangés et un avant/après en
clair avec ses mises en garde. Rien n'écrit un réglage, un profil ni un essai.

La Slice 10 (adaptative) ferme les écarts d'interaction et intègre : un
pincement primaire dans le vide ferme le menu contextuel (décision 70) ;
`barehands_test` ouvre le Tester à la voix, et les refus des portes d'entrée
des parcours voyagent sous leur code (décision 71) ; le § 12 du contrat devient
son module (`control_center_barehands_adaptive.js`, sans changement de
conduite) ; les boutons de la revue refusent comme la voix sous un essai en
attente, une veille demandée ferme le parcours ouvert, le rapport garde « Sera
enregistré » visible (décisions 56, 58, 59 amendées) ; l'onglet ne dit
« calibré » que de ce qu'un lecteur applique ; migrations v1/v2/v3 balayées.
La validation humaine sur webcam réelle est décrite dans
`tasks/jarvis-bare-hands-adaptive-calibration-benchmark/HUMAN-VALIDATION.md`.
