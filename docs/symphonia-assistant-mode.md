# Mode assistant Symphonia — contrat client (niveau 2)

En **mode assistant Symphonia**, le cerveau principal de Jarvis est l'**Assistant personnel (PA)** de la personne
dans Symphonia. Jarvis garde tout le reste : Voix, Chat, Control Center, réglages, scène, Tool Brain, services
locaux. Seul l'emplacement `BrainBackend` de Core change d'occupant, et seulement dans ce mode.

| | |
| --- | --- |
| **Fil (propriétaire)** | dépôt Symphonia, `docs/concepts/maestro-interface.md` : interface `maestro`, protocole `1`, routes, enveloppes, codes de refus. **Cette page ne le recopie pas** : elle dit ce que Jarvis en fait. |
| **Contrat typé client** | `jarvis/domain/symphonia_assistant.py` (résolveur de mode, états, raisons, enveloppes `to_payload()` / `from_payload()`, règle d'erreur), importé par les Slices 02 et 05 |
| **Fixtures** | `tests/fixtures/symphonia_assistant/` : copies conformes de celles de Symphonia (`tests/fixtures/maestro_interface/`) + `assistant_status_*.json` (propres à Jarvis). Changer l'un sans l'autre est interdit. |
| **Tests** | `tests/unit/test_symphonia_assistant_contract.py` (contrat) ; Slice 05 : `test_symphonia_assistant_containment.py` (§§ 1, 3, 8), `test_product_launcher_assistant.py` (§ 9), `test_assistant_status_js.py` (page) |
| **Origine** | handoff `jarvis-symphonia-pa-integration-v1` (Symphonia), Slice 01 ; décisions PM-D1..PM-D6 |
| **Statut** | contrat + types + fixtures (01). **Construit (Slice 05)** : ligne de commande (§ 1), containment (§ 3, `jarvis/runtime/assistant_containment.py`), relais `/api/status` et interface (§ 8, `jarvis/runtime/assistant_status.py`, `control_center_assistant.js`), lanceur Desktop (§ 9), exploitation (§ 14). Le backend (02) et le canal d'actions (04) suivent leurs Slices. |

Vocabulaire : **Maestro** est le futur nom du produit et le nom de l'interface côté Symphonia ; le code et le dépôt
restent **Jarvis** en V1 (`client.name = "jarvis"`). Le mot de réveil « Hey Jarvis » reste.

## 1. Choisir le mode (PM-D6)

Un seul résolveur, `resolve_assistant_mode(cli_mode=, cli_url=, environ=)`, lu par chaque processus à sa
composition : Core (`_brain_backend_from_env`, Slice 02), Control Center et Voix (Slice 05), lanceur (Slice 05).

| Source | Clé | Valeurs |
| --- | --- | --- |
| ligne de commande (prioritaire) | `--mode` | `local` \| `symphonia-assistant` |
| ligne de commande | `--symphonia-url` | `http(s)://hôte[:port]` |
| environnement | `JARVIS_ASSISTANT_MODE` | `local` \| `symphonia` (vide = `local`) |
| environnement | `JARVIS_SYMPHONIA_URL` | `http(s)://hôte[:port]` |

Règles :

- rien de posé = **mode local**, exactement le Jarvis d'aujourd'hui ;
- l'URL est une **origine** (ni chemin, ni requête, ni identifiant), normalisée ; `http` n'est admis que vers la
  boucle locale (`localhost`, `127.0.0.0/8`, `::1`), sinon `https` : le cookie de session voyage avec chaque requête ;
- refus **explicites**, jamais de retour silencieux au cerveau local (`AssistantModeError`, sous-classe de
  `ConfigurationError` : `jarvis.app.main` écrit une ligne `Jarvis: …` sur stderr et sort en **2**) :

  | Code | Cas |
  | --- | --- |
  | `assistant_mode_invalid` | valeur de mode inconnue |
  | `symphonia_url_missing` | mode assistant sans URL |
  | `symphonia_url_invalid` | URL illisible, schéma autre que http(s), chemin, requête, identifiant |
  | `symphonia_url_insecure` | `http` vers une autre machine |
  | `symphonia_url_without_mode` | `--symphonia-url` sans `--mode symphonia-assistant` (une URL seule ne change jamais de cerveau ; `JARVIS_SYMPHONIA_URL` seule est ignorée en mode local) |

- le mode ne change **jamais** à chaud ni à cause d'une panne réseau : un Symphonia injoignable donne l'état
  `degraded` (§ 4), pas le cerveau local ;
- le lanceur transmet le mode à chaque enfant par `AssistantModeConfig.to_environment()` (toujours explicite, y compris
  `JARVIS_ASSISTANT_MODE=local`).

Construit (Slice 05) : `--mode` et `--symphonia-url` existent sur `core`, `voice`, `control-center` et `launch`. Pour les
trois premiers, `jarvis.app._apply_cli_assistant_mode` les résout par `resolve_assistant_mode` et porte le résultat
dans `os.environ` (`to_environment()`) **avant** toute composition : chaque lecteur du processus (composition du cerveau
de Core, Voix, Control Center) et ses enfants relisent le même fait par le même résolveur. Sans option, rien n'est
touché (l'environnement ou le défaut local décide). `launch` résout lui-même (§ 9) pour sortir avec sa ligne
`jarvis-launch:`.

## 2. Identifiants : lien de connexion et cookie (PM-D2)

Symphonia n'a ni jeton d'API ni appairage : Jarvis s'authentifie comme un navigateur qui a racheté un **Launcher Login
Link** (lien à usage unique, 10 minutes, session `desktop` de 12 h pour l'**opérateur d'amorçage** du serveur — limite
V1). Détail du rachat, en-têtes et preuve en conditions réelles : contrat Symphonia § 3.

Sources du lien, lues par Core dans cet ordre chaque fois qu'il n'a pas de session valable (démarrage,
`auth_required`, `session_expired`) :

1. `JARVIS_SYMPHONIA_LOGIN_LINK` (le lien complet ou le jeton seul) — au démarrage seulement ;
2. `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` — chemin d'un fichier qui contient le lien ;
3. la **boîte de dépôt** `<racine runtime>/symphonia-login-link` (`login_link_inbox`), où le lanceur dépose un lien
   frais (§ 9). Core la **consomme** : il la lit puis l'efface, que le rachat réussisse ou non.

Règles : jamais sur la ligne de commande ; jamais dans un journal, `launcher.json`, `/v1/health`, `/api/status`, un
support bundle ni un message d'erreur (`login_link_token` et `SessionCookie` ne montrent jamais la valeur) ; le jeton
est racheté sur l'origine **configurée** (`redemption_url`), jamais sur l'hôte que le lien imprimé nomme. Le cookie
(nom et valeur tels que reçus, `parse_session_cookie`) vit **en mémoire** de Core en V1 : un redémarrage de Core
demande un nouveau lien (le lanceur Desktop en fournit un à chaque lancement). Le persister est hors V1.

## 3. Un seul cerveau qui répond (D04, containment — Slice 05)

En mode assistant, la seule source d'une réponse de fond est `BrainOrchestrator` → backend Symphonia. Chaque autre
chemin qui ferait répondre un modèle local est fermé ou refusé dans ce mode. Politique : `jarvis/runtime/assistant_containment.py`
(le mode vient toujours du résolveur unique). Inventaire ré-audité et **fermé** par la Slice 05, chaque ligne prouvée
par `tests/unit/test_symphonia_assistant_containment.py` (« preuve ») :

| Chemin local | Où | Fermeture (construite) | Preuve |
| --- | --- | --- | --- |
| Voix `legacy` : la surface Realtime répond elle-même, avec le catalogue d'outils Core et `claude_task` | `v2_config.VoiceArchitecture.LEGACY`, `runtime/realtime_tools.py` | composition **forcée** en compatibilité `continuous_brain` (catalogue vide, chaque tour complet part à Core) dans `voice_composition.resolve_voice_composition`, le seul point lu par la Voix, le Control Center, le graphe d'architecture et la bascule de Voix ; `voice_arch`, `voice_architecture` et `JARVIS_VOICE_ARCH` sont ignorés, jamais réécrits | `test_assistant_mode_forces_continuous_brain_without_delegation`, `test_containment_never_rewrites_the_stored_settings` |
| **Simple et Duplex (GPT-Live)** — le modèle vocal converse lui-même (manquait à l'inventaire de la Slice 01) | `voice_architecture.config` (Simple, Duplex), `runtime/live_frontend_session.py` | même composition forcée : aucune conversation directe, aucune session Live ouverte | idem (paramétré Simple, Front Brain, Duplex) |
| Front Brain « Luna » (`front_brain`) | `domain/voice_architecture.py` | jamais composé (même composition forcée) ; le choix reste enregistré | idem |
| Une pile sans contrôles de sortie sémantiques (Gemini Live) | `app._run_voice_v2` | la Voix refuse de démarrer **avant d'ouvrir quoi que ce soit** (`assistant_mode_voice_stack_refused`, journal `voice.assistant_mode.stack_refused`) | `test_voice_refuses_gemini_live_in_assistant_mode_before_opening_anything` |
| `ClaudeGateway` vers l'agent du Control Center | `runtime/claude_gateway.py` | non construit (capture continue) ; garde explicite dans `_run_voice_v2` | même test (journal `voice.assistant_mode.contained`) |
| Délégation Voix → Back Brain (`voice.delegate->core.job`) | `runtime/back_brain_delegation.py`, `live_delegation.py`, `voice_surface.back_brain_delegation` | composée à `False` ; ses deux seuls émetteurs (surfaces Simple / Front Brain et Duplex) ne sont plus composés. La route Core `POST /v1/conversations/{id}/back-brain/tasks` reste (jeton de Core, aucun émetteur dans ce mode) | `test_assistant_mode_forces_continuous_brain_without_delegation` |
| Bascule de Voix fantôme (identité publiée ≠ identité calculée) | `voice_switch.plan_voice_switch` | les deux côtés passent par la composition forcée | `test_no_phantom_voice_switch_while_the_stored_choice_is_ignored` |
| Agent local interrogé sans Core : `POST /api/agent/ask` (Core local, passerelle, panneau), `/api/agent/send` (« Message direct au brain »), `/api/agent/start`, `/api/agent/restart`, `/api/agent/console/open` (console Windows du CLI), `/api/agent/bindings/activate` (cerveaux de Board) | `runtime/control_center.py` | **`409 assistant_mode_local_brain_refused`** avant toute lecture du corps, journal `agent.assistant_mode_refused` ; l'agent local n'est **ni démarré ni adopté** au démarrage du Control Center (journal `agent.assistant_mode_skipped`) ; `/api/agent/kill` reste | `test_every_route_that_would_make_the_local_agent_answer_is_refused` |
| Choix du cerveau principal (`provider` « CLI du cerveau », `model` du cerveau Core) | `PATCH /api/brains/core/config`, `control_center_brain_config_panel.js` | descripteur `editable: false`, `locked_by: "assistant_mode"` et la raison ; écriture refusée **`423 brain_config_field_locked`** ; la fenêtre du cerveau l'affiche en lecture seule (rendu existant). `instructions` et `delegation` restent | `test_the_core_brain_picker_is_locked_with_its_reason` |
| `cli.agent`, `voice_arch`, `voice_architecture`, `voice.brain_compatibility` par `POST /api/settings` | `ControlCenter.save_settings` | un **changement** est refusé **`409 assistant_mode_setting_locked`** (en-tête `X-Jarvis-Error-Code`), rien n'est écrit ; renvoyer la valeur affichée et tout autre réglage restent acceptés | `test_changing_the_main_brain_or_the_voice_architecture_is_refused`, `test_saving_the_form_as_shown_is_accepted_and_other_settings_are_preserved` |
| `JARVIS_AGENT_CLI` | `agent_settings.effective_agent_cli` | sans effet sur la réponse : il ne choisit que l'agent local, qui ne répond plus | — |

Le Tool Brain (décisions d'interface, éteint par défaut) n'est pas un cerveau qui répond : il reste. Les travaux de fond
de Core qui ne répondent pas à la personne (consolidation de la mémoire, enrichissement du contexte) restent. Les
réglages et effets de Jarvis restent ; seuls les contrôles qui contredisent le mode sont verrouillés (D06) :

| Surface | En mode assistant |
| --- | --- |
| Réglages › Avancé › Architecture & compatibilité | bandeau « Mode assistant Symphonia … » ; architecture versionnée et mode vocal historique désactivés (montrés, conservés) ; pile et modèle de compatibilité **laissés** : ce sont ceux de la voix (OpenAI Realtime exigée) |
| Architecture & Agents › fenêtre du cerveau Core | CLI et modèle en lecture seule avec la raison |
| Panneau Agents (carte du brain) | « Message direct au brain » remplacé par une phrase ; Démarrer, Redémarrer, Console Windows désactivés (« fermé en mode assistant ») ; Arrêter reste |

## 4. État de connexion

`ConnectionState` : `connecting` → `ready` ; `ready` → `reconnecting` ; `connecting` / `reconnecting` → `degraded` ;
`degraded` → `ready`. La connexion s'établit **au démarrage de Core** (rachat du lien, enregistrement de la Maestro
Session), pas au premier tour, pour que l'état soit visible avant que la personne parle.

| État | Quand |
| --- | --- |
| `connecting` | démarrage : aucune session encore |
| `ready` | cookie valable, Maestro Session vivante, PA résolu (`assistant.display_name` connu) |
| `reconnecting` | depuis `ready`, perte passagère (session inconnue ou expirée côté serveur, coupure du long-poll) ; ré-enregistrement immédiat ; au-delà de `RECONNECT_WINDOW_S` (10 s) → `degraded` |
| `degraded` | une `DegradedReason`, rouge et **persistant** jusqu'au retour de `ready` |

| `DegradedReason` | Origine | Reprise (`RETRY_POLICY`) |
| --- | --- | --- |
| `symphonia_unreachable` | transport (connexion, délai), 502/503/504 sans code | `backoff` : 1, 2, 4, 8, 16, 30 s (plafond), ±20 % |
| `symphonia_error` | 5xx avec code, réponse illisible, `identity_unavailable`, `maestro_session_limit` | `backoff` |
| `pa_unavailable` | `maestro_pa_unavailable`, `conversation_central_required` | `backoff` |
| `auth_required` | pas de lien, lien refusé (`login_link_invalid`, `login_link_malformed`), `401 auth_required` | `credential` : aucun appel réseau, relecture locale des sources de lien toutes les 2 s |
| `session_expired` | `401 session_expired` (« connexion à renouveler ») | `credential` |
| `access_refused` | 403 de classe d'accès ou d'origine (`request_forbidden_origin` : déploiement à corriger) | `slow` : 300 s |
| `protocol_mismatch` | `maestro_protocol_unsupported`, enveloppe refusée, écho absent, `forbidden` + `unclassified_route` (serveur sans Maestro) | `slow` : 300 s |

La table complète code → réaction est `classify_refusal` ; la règle de lecture d'une erreur (code de premier niveau,
sinon `error.code`, sinon `http_<statut>`) est `refusal_from_payload`. `details` n'est jamais prononcé ni journalisé
en entier (il peut porter une trace du serveur). La réaction `reregister` (session inconnue ou expirée) passe par
`reconnecting` sans dégrader ; `ignore` (résultat d'action tardif) se journalise seulement.

## 5. Un tour en mode assistant (Slice 02)

Le backend `SymphoniaPersonalAssistantBrainBackend` (`jarvis/adapters/symphonia_brain.py`) suit les conventions de
`ControlCenterBrainBackend` : une session `aiohttp` paresseuse derrière un verrou, `CancelledError` toujours propagé,
jetons d'erreur stables, `DiagnosticSink`. Requêtes : en-têtes du contrat Symphonia § 3.3 (cookie posé **à la main**,
aucune jarre de cookies, pas d'`Origin`, `X-Maestro-Protocol: 1`), redirections jamais suivies.

1. Pas `ready` : en `connecting` / `reconnecting`, attendre au plus `TURN_CONNECT_GRACE_S` (5 s) ; sinon **échec
   immédiat** : parole d'erreur `DEGRADED_MESSAGES[raison]` (`SpeechKind.ERROR`), `FAILED` avec la classe
   `NOT_READY_FAILURE[raison]` (`symphonia_unreachable`, `symphonia_auth_required`…). **Aucune réponse locale.**
2. `ACCEPTED` (« Demande transmise à <nom du PA>. »), puis `POST …/messages` avec `TurnDispatch.for_turn(texte,
   correlation_id, session)`. Échec de transport : un seul nouvel essai immédiat, même `client_request_id` (rejeu
   idempotent côté serveur) ; puis `symphonia_unreachable`. Refus `reregister` : ré-enregistrer puis un seul nouvel
   essai. `TurnDispatched.from_payload(…, expected_session_id=…)` exige l'écho, sinon `protocol_mismatch`.
3. Sondage `GET …/messages/<turn_id>` toutes les `TURN_POLL_INTERVAL_S` (1 s), `TurnOutcome` :
   `done` → `COMPLETED` + `SPEECH` du texte `message.content` (rien n'est dit s'il est vide) ;
   `failed` → parole d'erreur + `FAILED` `symphonia_turn_stopped` (`assistant_turn_stopped`) ou `symphonia_turn_failed`
   (le `error.code` du serveur va au diagnostic, jamais dans la parole) ; `turn_not_found` → `symphonia_turn_lost`.
4. Délai : `JARVIS_BRAIN_TIMEOUT_S` (défaut 600 s, comme aujourd'hui) → arrêt demandé, `symphonia_turn_timeout`.
5. Annulation par Core (`CancelledError`, nouvelle prise de parole) : `POST …/stop` `TurnStop(conversation, turn_id)`
   borné à `STOP_TIMEOUT_S` (3 s), protégé de l'annulation, puis l'annulation est relancée. Le `turn_id` garantit que
   Jarvis n'arrête jamais un tour tapé sur la page Home.
6. Un tour `addressing = uncertain` (mode continu) **n'est pas transmis** en V1 : Symphonia n'a pas de convention
   « pas pour moi », le PA répondrait à une phrase captée à côté. Le tour se solde `COMPLETED` sans parole et une
   trace `info` `core.brain.symphonia.uncertain_dropped`. (Question ouverte pour une V2 : porter l'adressage.)
7. Pièces jointes (`turn.attachments`) : non transmises en V1 ; trace `warning`
   `core.brain.symphonia.attachments_dropped`.

Les marqueurs propres à l'agent du Control Center (`[pas-pour-moi]`, reformulations retirées / redites) ne
s'appliquent pas : le PA ne les connaît pas.

## 6. Conversations (PM-D1)

Correspondance d'identité : contrat Symphonia § 6.4. Côté Jarvis : chaque `conversation_id` (voix, Chat, Boards)
aboutit à **la** conversation Home courante du PA ; Jarvis n'envoie jamais de poignée de conversation, il suit donc
une « Nouvelle conversation » faite dans Symphonia ; `correlation_id` → `client_request_id` = `jarvis:<correlation_id>`
(`client_request_id()`) ; `work_id` reste `brain-turn:<correlation_id>`. Les tours Jarvis sont visibles sur le rail Home
de Symphonia (même PA, même fil).

## 7. Capacités optionnelles de Core (PM-D5)

| Capacité sondée par Core | Backend Symphonia V1 | Conséquence |
| --- | --- | --- |
| `board_host` (`v2_app.py`) | **absente** | pas de cerveaux de Board côté agent local ; Core garde ses Boards |
| `next_notices` | **absente** | pas de relais spontanés (fin de sous-agent local) ; les messages autonomes du PA restent dans Symphonia en V1 |
| `attach_diagnostics` | fournie | journal de Core |
| `observe_interaction_mode` | **absente** | le mode d'interaction n'est pas transmis au PA en V1 |
| `run_turn_with_context` (`ContextAwareBrainBackend`) | **absente** en V1 | Core appelle `run_turn(turn, state, emit)` ; le contexte de travail local ne part pas |
| `base_url` (journal de démarrage de `app.py`) | fournie : l'origine Symphonia | la ligne « Cerveau relié… » nomme Symphonia |
| `close()` | fournie | ferme le long-poll, tente `…/close` (borné), ferme la session HTTP |

La Slice 02 prouve que Core démarre et sert sans les capacités absentes.

## 8. Où l'état se lit

Un seul bloc, `AssistantConnectionStatus.to_payload()` (fixtures `assistant_status_local.json`,
`assistant_status_ready.json`, `assistant_status_degraded.json`), publié à trois endroits sans être recalculé :

| Surface | Champ | Propriétaire |
| --- | --- | --- |
| Core `GET /v1/health` | `assistant` | Slice 02 |
| Control Center `GET /api/status` (sondé chaque seconde par la page) | `assistant`, relu de Core dans le même battement que les autres lectures | Slice 05 |
| `launcher.json` (et `--state-file`) | `assistant` | Slice 05 |

En mode local le bloc vaut `{"mode": "local"}`. La page montre `degraded` en **rouge persistant** avec `message` et la
prochaine tentative (`next_attempt_at`, `attempts`), et le nom du PA quand `ready` (Slice 05, interface existante
conservée).

Construit (Slice 05) :

- **Relais** (`jarvis/runtime/assistant_status.py`, `AssistantStatusView`) : en mode local, `{"mode": "local"}` sans
  aucune lecture de Core ; en mode assistant, `GET /v1/health` de Core sur sa propre connexion (jeton relu sur 401,
  délai 2 s), **dans le même `asyncio.gather` que les autres lectures du battement**, bloc validé par
  `AssistantConnectionStatus.from_payload` puis rendu **tel que reçu**. Core injoignable, bloc absent (Core d'avant
  la Slice 02) ou illisible : `{"mode": "local"}` — la page dit déjà « Core injoignable » par ses autres lectures —
  et la cause au journal une fois par série (`ui.assistant_status_unavailable`, code
  `assistant_status_core_unreachable|block_missing|block_invalid`), le retour une fois
  (`ui.assistant_status_recovered`). Un Core en mode local derrière un Control Center en mode assistant est relayé tel
  quel et dit (`assistant_status_mode_mismatch`) : l'agent local reste fermé, rien ne répondrait.
- **`assistant_containment`** (à côté de `assistant` dans `/api/status` et dans `/api/settings`) : ce que CE processus
  verrouille (`active`, `symphonia_origin`, `locked_settings`, codes). Jamais un état de connexion : il ne dépend pas
  de Core, la page garde ses verrous même Core injoignable.
- **Page** (`control_center_assistant.js`, `window.JarvisAssistantStatus`) : puce `#assistantBanner` en haut à droite
  (même puce que GPT-Live, classe `.live-banner`, rang 35 ; les deux ne coexistent pas, la voix n'ouvre aucune session
  Live dans ce mode) :

  | `connection` | Puce |
  | --- | --- |
  | `degraded` | rouge, persistante : **« SYMPHONIA INACCESSIBLE · MODE DÉGRADÉ »**, la phrase de Core (`message`), « Nouvel essai dans N s · K tentatives · depuis … » (compte à rebours vivant, chaque seconde) ; politique `credential` : « En attente d'un nouveau lien de connexion » ; `aria-live="assertive"` |
  | `connecting` / `reconnecting` | ambre, calme : « CONNEXION À SYMPHONIA » / « RECONNEXION À SYMPHONIA », ce qui se passe, depuis combien de temps |
  | `ready`, mode local, Core injoignable | aucune puce |

  Le nom du PA (`pa.display_name`) remplace « Jarvis » là où la page nommait déjà l'assistant : bulles du Chat et
  ligne « Agent » du sous-menu JARVIS de la roue (« Agent : Alfred · prêt », « inaccessible · mode dégradé »). Le code,
  le titre de la page et le mot de réveil restent Jarvis (D07). Texte jamais tronqué (repli sur plusieurs lignes).

## 9. Lancement, focus, amorçage — Desktop

Contrat demandé par la tâche sœur `symphonia-desktop-shell-pa-v1` : Desktop lance Jarvis, ne le reconstruit pas.
Point d'entrée : **`launch`** (`jarvis/runtime/product_launcher.py`), le seul qui possède déjà l'instance unique
(`InstanceLock`, `<racine runtime>/launcher.lock`), l'état publié (`launcher.json`) et la réouverture
(`reopen_running`). **Construit (Slice 05)** ; preuve : `tests/unit/test_product_launcher_assistant.py`.

### 9.1 Commande (une par système)

| Cas | Commande |
| --- | --- |
| Windows, produit installé | `<install>\runtime\python\python.exe -B -m jarvis launch --mode symphonia-assistant --symphonia-url <origine> [--state-file <chemin>]`, lancé avec `CREATE_NO_WINDOW` et stderr capturé (pas `pythonw.exe`, qui n'a pas de stderr) |
| macOS, produit installé | `<JARVIS.app>/Contents/Resources/package/runtime/python/bin/python3 -B -m jarvis launch …` (mêmes arguments ; `docs/macos-portability.md`) |
| Checkout de développement | `<checkout>/.venv/Scripts/python.exe` (Windows) ou `<checkout>/.venv/bin/python` `-m jarvis launch …`, **dossier courant = le checkout** (sa racine runtime de développement est `./runtime`, sauf `JARVIS_RUNTIME_DIR`), URL locale admise (`http://127.0.0.1:8000`) |

Environnement fourni par Desktop : `JARVIS_SYMPHONIA_LOGIN_LINK_FILE=<fichier 0600 contenant le lien>` (ou
`JARVIS_SYMPHONIA_LOGIN_LINK`), `JARVIS_LAUNCHER_NOTIFY=stderr` (jamais de boîte de dialogue), au besoin
`JARVIS_OPEN_BROWSER=0`, et en développement à côté d'un autre Jarvis : `JARVIS_CORE_PORT`, `JARVIS_UI_PORT`,
`JARVIS_DATA_ROOT`. **Aucun identifiant sur la ligne de commande.**

Commandes exactes (développement ; `<origine>` = l'origine Symphonia, `http://127.0.0.1:8000` en local) :

```powershell
# Windows, checkout de développement (PowerShell). Desktop : CREATE_NO_WINDOW, stderr capturé.
cd C:\Dev\Jarvis
$env:JARVIS_SYMPHONIA_LOGIN_LINK_FILE = "$env:TEMP\maestro-link.txt"   # écrit par Desktop, droits de l'utilisateur
$env:JARVIS_LAUNCHER_NOTIFY = "stderr"
.\.venv\Scripts\python.exe -B -m jarvis launch --mode symphonia-assistant --symphonia-url http://127.0.0.1:8000 --state-file "$env:LOCALAPPDATA\Symphonia\jarvis-state.json"
```

```bash
# Linux, checkout de développement (bac à sable à côté d'un autre Jarvis : ports et racines propres).
cd ~/Projects/Jarvis
JARVIS_SYMPHONIA_LOGIN_LINK_FILE=/run/user/$UID/maestro-link.txt \
JARVIS_LAUNCHER_NOTIFY=stderr JARVIS_CORE_PORT=18773 JARVIS_UI_PORT=18774 \
JARVIS_RUNTIME_DIR=/var/tmp/jarvis-maestro/runtime JARVIS_DATA_ROOT=/var/tmp/jarvis-maestro/data \
.venv/bin/python -B -m jarvis launch --mode symphonia-assistant --symphonia-url http://127.0.0.1:8000 \
  --state-file /var/tmp/jarvis-maestro/state.json
```

Produit installé : mêmes arguments avec `<install>\runtime\python\python.exe -B -m jarvis launch …` (§ 9.1).

### 9.2 Comportement de `launch` en mode assistant

1. Résoudre le mode (§ 1) ; refus → sortie **2**.
2. Admission : produit installé comme aujourd'hui ; checkout de développement **admis seulement en mode assistant**
   (le mode local garde le refus `not_installed_product`).
3. Remise du lien : s'il y en a un, il est déposé dans la boîte `<racine runtime>/symphonia-login-link` (écriture
   atomique, droits du seul utilisateur) et le fichier source est effacé. Jamais copié ailleurs.
4. Instance unique : verrou tenu par un autre lanceur → lire `launcher.json` ; même mode et même origine → rouvrir la
   page (`reopen_running`) et sortir **0** (le lien déposé à l'étape 3 renouvelle la session de l'instance en cours :
   son Core consomme la boîte) ; autre mode ou autre origine → sortie **4** `already_running_other_mode` ;
   `launcher.json` illisible (instance en démarrage) → sortie **0**.
5. Verrou libre mais un Core répond déjà sur le port configuré (Jarvis lancé hors lanceur) → sortie **3**
   `ports_in_use` ; aucune tentative d'adoption.
6. Démarrage des enfants avec `to_environment()` ; la suite est le lanceur d'aujourd'hui.

« Focus » en V1 = rouvrir la page du Control Center dans le navigateur par défaut (`webbrowser.open`, ce que fait
`reopen_running`) : Jarvis n'a pas de fenêtre native, Desktop ne doit supposer aucun handle de fenêtre.

Précisions de la construction (Slice 05) :

- point 3 : lien lu de `JARVIS_SYMPHONIA_LOGIN_LINK`, sinon du fichier `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` ; vérifié
  (`login_link_token`) avant tout dépôt — mal formé → **2** `login_link_malformed`, fichier illisible → **2**
  `login_link_unreadable` ; écrit `O_EXCL` `0600` puis `os.replace` ; le fichier source est effacé ; les deux variables
  sont **retirées** de l'environnement de chaque enfant (Core lit la boîte, source 3 du § 2) ; ni le lien ni le chemin
  du fichier ne sont journalisés ou dits. Un lien déposé est **retiré** quand cette invocation sort en 3 ou 4, et la
  boîte est effacée à l'arrêt de l'instance (un lien non consommé ne sert plus) ;
- point 4 : le mode de l'instance en cours est lu dans `launcher.json` (`assistant_mode`, sinon `assistant`, une v1 =
  mode local) ;
- point 5 : sonde TCP bornée (0,5 s) des ports de Core **et** du Control Center, en mode assistant seulement (le mode
  local garde son comportement : l'enfant échoue et le dit) ;
- mode local : inchangé, y compris la sortie **1** d'un refus (`not_installed_product`) ; la ligne `jarvis-launch:`
  est écrite aussi (sans stderr, `pythonw.exe` : rien).

### 9.3 Codes de sortie et stderr

| Code | Sens |
| --- | --- |
| 0 | instance déjà ouverte dans le même mode (page rouverte) ; ou arrêt propre après « Quitter JARVIS » |
| 1 | échec du lancement (enfant impossible, Core pas prêt dans le délai…) |
| 2 | configuration refusée (mode, URL, admission) |
| 3 | `ports_in_use` |
| 4 | `already_running_other_mode` |
| 130 | Ctrl+C |

En cas d'échec, la **dernière ligne de stderr** est exactement `jarvis-launch: <code>: <message>` (une ligne, sans
identifiant ni chemin d'identifiant), `<code>` étant le code stable (`symphonia_url_missing`, `ports_in_use`,
`child_unstartable`…).

### 9.4 Fichier d'état

`<racine runtime>/launcher.json`, recopié à l'identique dans `--state-file` quand il est donné, écrit atomiquement,
effacé à l'arrêt. `schema: "jarvis.launcher-state"`, **`schema_version: 2`** ajoute à la version 1 :

| Champ | Valeurs |
| --- | --- |
| `phase` | `starting` (avant Core et Control Center prêts) \| `running` \| `stopping` |
| `assistant` | le bloc du § 8, relu de Core `/v1/health` par la boucle de veille (au plus toutes les 2 s) ; `{"mode": "local"}` d'emblée en mode local ; `null` en mode assistant tant que Core n'a pas répondu ; un corps illisible garde le dernier bloc publié |
| `assistant_mode` | **ajout de la construction** : `{"mode": "local" \| "symphonia", "symphonia_origin": <origine> \| null}`, le mode **configuré** du lanceur (ce que ses enfants ont reçu) ; lu par une seconde invocation (§ 9.2 point 4) même avant que Core ait publié son bloc |

`launcher.json` est publié dès `phase: starting` (avant Core). Un `--state-file` dont la **première** écriture échoue
arrête le lancement (**1** `state_file_unwritable` : Desktop n'aurait aucun moyen de savoir que Jarvis tourne) ; une
écriture suivante qui échoue est journalisée.

Desktop sait que Jarvis est utilisable quand `phase = running` et `assistant.connection = ready` ; un fichier absent
après la sortie du processus = échec, expliqué par le code de sortie et la ligne stderr.

## 10. Capacités locales (Slice 04, vue client)

- Manifeste à l'enregistrement : vide (`[]`) jusqu'à la Slice 04, puis une **liste blanche explicite** de capacités
  en lecture (`side_effect: read`, plafond V1 côté Symphonia). Rien de générique : ni shell, ni fichier, ni DOM.
- Exécution : seulement par un chemin Jarvis existant qui applique sa propre politique. Constat de lecture qui corrige
  la prémisse de PM-D4 : `POST /v1/mcp/tools/call` n'exécute que les outils des **plugins MCP** (`<plugin_id>.<nom>`)
  et refuse les noms natifs (`native_tool_call_directly`) ; les outils natifs décrits par `mcp_tool_meta.ToolMeta`
  sont servis par les serveurs MCP stdio du cerveau, pas par une route de Core. Le chemin natif candidat est
  `CoreToolRouter` (`POST /v1/tools/call`, politique `V2ActionBroker`, dont les `ActionImpact.READ_ONLY` :
  `memory_search`, `calendar_list`, `calendar_get`, `drive_search`, `drive_get`, `drive_read`). La Slice 04 choisit et
  prouve.
- Chaque action : jamais commencée après son `deadline` (`ActionRequest.expired`) ; un refus de la politique locale
  ou de la personne → `denied` ; indisponible → `unavailable` ; échec → `error` ; abandon local → `timeout`
  (`ActionResult`). Un résultat tardif refusé par le serveur est journalisé et oublié.

## 11. Journal

`RuntimeJournal` de Core, événements `core.brain.symphonia.*` : changement d'état (`connection`, `reason`, `attempts`),
enregistrement / renouvellement après interruption / remplacement / fermeture de session (identifiants seulement),
tour transmis / terminé / échoué (`correlation_id`, `turn_id`, code), tours non transmis (incertain, pièces jointes).
Le chemin normal est journalisé en `info`. Jamais un jeton, un cookie, un lien, le texte d'un tour ni `details`.

## 12. Requis, défaut, interdit

- **Requis** : mode explicite ; refus typés ; aucune réponse locale en mode assistant ; écho de session vérifié ;
  état publié au § 8 ; reprise automatique ; secrets hors de tout enregistrement.
- **Défaut** : mode local ; bail 60 s, attente 25 s, sondage 1 s, délai du tour 600 s, manifeste vide.
- **Interdit** : basculer de cerveau sur une panne ; rejouer un tour en local ; un identifiant en argument de
  commande ; suivre une redirection de rachat ; envoyer un jeton à une autre origine que celle configurée ; une jarre
  de cookies implicite ; un canal entrant sur la machine de la personne ; une capacité générique.

## 13. Répartition

| Slice | Dépôt | Possède |
| --- | --- | --- |
| 01 | les deux | ce contrat, le contrat Symphonia, `jarvis/domain/symphonia_assistant.py`, les fixtures |
| 02 | Jarvis | `jarvis/adapters/symphonia_brain.py`, `_brain_backend_from_env`, connexion et état dans Core (`/v1/health`) |
| 03 | Symphonia | routes de session, champ d'entrée, liaison de run, module `maestro` |
| 04 | les deux | canal d'actions, liste blanche, outils `maestro.*` |
| 05 | Jarvis | `argparse` / `launch`, containment (§ 3), `/api/status`, interface, `launcher.json` v2 |

## 14. Exploitation (opérateur)

Lancer Jarvis comme application de l'assistant Symphonia, sans Desktop :

| Besoin | Commande / réglage |
| --- | --- |
| tout lancer (instance unique, focus, état) | `python -B -m jarvis launch --mode symphonia-assistant --symphonia-url <origine>` (§ 9) |
| processus séparés (développement) | `python -m jarvis core --mode symphonia-assistant --symphonia-url <origine>`, puis `control-center` et `voice` avec les **mêmes** options (ou `JARVIS_ASSISTANT_MODE=symphonia` + `JARVIS_SYMPHONIA_URL` dans l'environnement de chacun) |
| identifiant | un Launcher Login Link de Symphonia (`python -m app.Displayer.backend.auth.launcher_link --port N` côté Symphonia) dans `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` ou déposé dans `<runtime>/symphonia-login-link` ; jamais en argument |
| revenir au mode local | ne rien passer (ou `--mode local`) : Jarvis d'avant, réglages enregistrés repris tels quels |
| bac à sable à côté du Jarvis vivant | `JARVIS_CORE_PORT`, `JARVIS_UI_PORT`, `JARVIS_RUNTIME_DIR`, `JARVIS_DATA_ROOT` propres, `JARVIS_OPEN_BROWSER=0` |

Ce que l'on lit pour diagnostiquer (journal du runtime, `trace.jsonl` / `errors.jsonl`) :

| Événement | Sens |
| --- | --- |
| `ui.assistant_mode` | mode retenu par le Control Center (`mode`, `source`, `symphonia_origin`) |
| `agent.assistant_mode_skipped` | agent local non démarré (normal en mode assistant) |
| `agent.assistant_mode_refused` | une route de l'agent local a été appelée et refusée (`route`) : un Core resté en mode local, ou un client à corriger |
| `settings.assistant_mode_locked` | un changement du cerveau ou de l'architecture vocale refusé (`settings`) |
| `voice.assistant_mode.contained` / `.stack_refused` | voix composée en `continuous_brain` / refusée (Gemini Live) |
| `ui.assistant_status_unavailable` / `_recovered` | le bloc `assistant` de Core n'a pas pu être relayé (code), puis de nouveau |
| `launcher.login_link_deposited`, `launcher.already_running_other_mode`, `launcher.ports_in_use`, `launcher.assistant_status` | lanceur (§ 9) |

La page montre l'état de la connexion (§ 8) ; `GET /api/status` → `assistant` le donne brut.

