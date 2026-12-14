# Mode assistant Symphonia — contrat client (niveau 2)

En **mode assistant Symphonia**, le cerveau principal de Jarvis est l'**Assistant personnel (PA)** de la personne
dans Symphonia. Jarvis garde tout le reste : Voix, Chat, Control Center, réglages, scène, Tool Brain, services
locaux. Seul l'emplacement `BrainBackend` de Core change d'occupant, et seulement dans ce mode.

| | |
| --- | --- |
| **Fil (propriétaire)** | dépôt Symphonia, `docs/concepts/maestro-interface.md` : interface `maestro`, protocole `1`, routes, enveloppes, codes de refus. **Cette page ne le recopie pas** : elle dit ce que Jarvis en fait. |
| **Contrat typé client** | `jarvis/domain/symphonia_assistant.py` (résolveur de mode, états, raisons, enveloppes `to_payload()` / `from_payload()`, règle d'erreur), importé par les Slices 02 et 05 |
| **Fixtures** | `tests/fixtures/symphonia_assistant/` : copies conformes de celles de Symphonia (`tests/fixtures/maestro_interface/`) + `assistant_status_*.json` (propres à Jarvis). Changer l'un sans l'autre est interdit. Activité de la boule (§ 8 bis) : `tests/fixtures/maestro_activity/orb_activity_v1.json`, identique à l'octet au même chemin dans Symphonia. |
| **Tests** | `tests/unit/test_symphonia_assistant_contract.py` (contrat) ; `tests/unit/test_symphonia_brain_backend.py` (backend, contre le faux serveur `tests/fakes/fake_symphonia.py`) ; `tests/unit/test_symphonia_capabilities.py` (liste blanche, exécuteur, vrai `CoreToolRouter`) ; Slice 05 : `test_symphonia_assistant_containment.py` (§§ 1, 3, 8), D04 révisée : `tests/integration/test_maestro_duplex_delegation.py` (§ 5 bis), `test_product_launcher_assistant.py` (§ 9), `test_assistant_status_js.py` (page) ; Slice 06 : `test_back_brain_protocol.py::test_assistant_mode_refuses_a_back_brain_task_before_reading_or_reserving_anything` (§ 3) |
| **Origine** | handoff `jarvis-symphonia-pa-integration-v1` (Symphonia), Slice 01 ; décisions PM-D1..PM-D6 |
| **Statut** | contrat + types + fixtures (01). **Construit (Slice 02)** : le backend et la connexion de Core (`jarvis/adapters/symphonia_brain.py`), la sélection dans `_brain_backend_from_env`, le bloc `assistant` de `/v1/health` — §§ 2, 4-8 et 11, marqués **[construit]**. **Construit (Slice 04)** : les capacités locales (§ 10 : liste blanche `memory_search`, exécution par `CoreToolRouter`, une tâche par action) et leur journal (§ 11), éprouvés contre un vrai Displayer. **Construit (Slice 05)** : ligne de commande (§ 1), containment (§ 3, `jarvis/runtime/assistant_containment.py`), relais `/api/status` et interface (§ 8, `jarvis/runtime/assistant_status.py`, `control_center_assistant.js`), lanceur Desktop (§ 9), exploitation (§ 14). **Slice 06** : route Back Brain de Core refusée (§ 3), PA relu après un changement sur la page Home (§ 4) ; **[éprouvé] de bout en bout** (2026-11-27, vrai Displayer, Jarvis lancé par `launch`, modèle du PA scripté côté serveur) : tour écrit et tour vocal (§ 5), identité du PA (§ 4), capacité locale (§ 10), panne et reprise (§ 4), état publié (§ 8), lancement, focus, arrêt (§ 9), mode local inchangé (§ 1). Le tour avec un VRAI modèle reste dû (compte fournisseur à décider par l'Humain). |

Vocabulaire : **Maestro** est le nom du produit (décision PM-D8 du 2026-11-28) et le nom de l'interface côté
Symphonia ; **Jarvis** reste le nom de code du dépôt et du client (`client.name = "jarvis"`).

**Règle du nom (PM-D8)** — dans tous les modes, mode local compris :

- **change** : tout texte qu'une personne voit ou entend nomme le produit « Maestro » — titre de la page, en-tête et
  marque des Réglages (« MAESTRO » là où la marque est en capitales par son littéral), roue, puces et bandeaux,
  fenêtre de préparation et « Quitter Maestro », messages et erreurs du Control Center, notifications et boîtes de
  message du lanceur, textes de l'installeur (nom affiché, pas le chemin), transcription lisible, messages d'erreur
  qu'une capacité locale renvoie au PA (§ 10) ;
- **reste** : le paquet Python `jarvis` et `python -m jarvis …`, les options de ligne de commande, les variables
  `JARVIS_*`, les noms de fichiers et de dossiers (`Documents\Jarvis`, `%LOCALAPPDATA%\CIRCOE\Jarvis`,
  `Jarvis.app`, le raccourci `JARVIS.lnk`), les champs d'état du lanceur, le préfixe `jarvis-launch:` et la ligne
  `Jarvis: …` de la ligne de commande (§ 1), les codes du journal, les chemins d'API, l'en-tête `X-Jarvis-Error-Code`,
  le nom de code du fil `client.name = "jarvis"`, et le mot de réveil « Hey Jarvis » avec son libellé et les phrases
  qui disent de le prononcer ;
- **hors périmètre** : le persona du cerveau local (« Tu es JARVIS… ») et les consignes que lisent ses modèles et
  sous-agents ; les versions publiées et immuables (prefabs de base `jarvis.*` v1, scénarios officiels du Test Lab).
- **adresse** (décision Humain D8, 2026-12-01) : « Maestro » prononcé **adresse** une phrase exactement comme
  « Jarvis », dans tous les modes — n'importe où dans la phrase (« Ouvre Work, Maestro », « hey Maestro, … »,
  « merci Maestro ») pour le classement d'adressage de la Voix, en tête (« Maestro, … ») pour le vocatif d'une
  séance PRESENTATION ; minuscules, majuscules et accents indifférents (« MAËSTRO »). « Maestro mute » vaut
  « Jarvis mute ». Le mot d'éveil acoustique « Hey Jarvis » est inchangé. Une seule source :
  `jarvis/domain/address_name.py` (`ADDRESS_NAMES`, `mentions_address_name`, `opens_with_address_name`) ; tests
  `tests/unit/test_address_name.py`. La règle qui protège des conversations de la pièce reste : sans nom, hors de la
  fenêtre d'engagement (30 s), une phrase est d'adressage incertain (§ 5.6).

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

**[construit]** Détails fixés par la Slice 02 (`SymphoniaConnection`) :

- la variable est lue une fois, à la construction du backend ; le fichier est relu à chaque besoin (il appartient à qui
  l'a posé : Core ne l'efface pas) ; la boîte est lue puis effacée, même illisible ;
- un lien **présenté** (le serveur a répondu, quel que soit le statut) ne l'est plus jamais : Core garde en mémoire
  l'empreinte SHA-256 du jeton, pas le jeton. Un fichier qui garde un lien déjà racheté ne coûte donc aucun appel ; un
  lien neuf écrit dans le même fichier est repris au contrôle suivant (`CREDENTIAL_CHECK_S`) ;
- un rachat resté **sans réponse HTTP** (Symphonia éteint) ne consomme pas le lien : il est gardé en mémoire et
  représenté au prochain essai, au rythme de `symphonia_unreachable` ;
- un lien mal formé est signalé une fois (`login_link_refused`, `login_link_malformed`) puis ignoré tant qu'il ne
  change pas ;
- le cookie expiré **localement** (`expires_at` dépassé) est abandonné comme un `401 session_expired`.

**[éprouvé, Slice 06]** Le cookie survit à un redémarrage de Symphonia (la session d'utilisateur est en base, contrat
Symphonia § 3.5) : après un redémarrage du Displayer, Core ré-enregistre sa Maestro Session avec le même cookie, sans
nouveau lien. Seule la Maestro Session est perdue (mémoire du serveur, contrat Symphonia § 5.5).

Règles : jamais sur la ligne de commande ; jamais dans un journal, `launcher.json`, `/v1/health`, `/api/status`, un
support bundle ni un message d'erreur (`login_link_token` et `SessionCookie` ne montrent jamais la valeur) ; le jeton
est racheté sur l'origine **configurée** (`redemption_url`), jamais sur l'hôte que le lien imprimé nomme. Le cookie
(nom et valeur tels que reçus, `parse_session_cookie`) vit **en mémoire** de Core en V1 : un redémarrage de Core
demande un nouveau lien (le lanceur Desktop en fournit un à chaque lancement). Le persister est hors V1.

## 3. Un seul cerveau de fond (D04, révisée le 2026-12-08 ; containment — Slice 05)

En mode assistant, la seule source d'une réponse de fond est `BrainOrchestrator` → backend Symphonia. Chaque autre
chemin qui ferait répondre un modèle local est fermé ou refusé dans ce mode.

**D04 révisée** (décisions Humain D01, D02, Q2 et Q3 du 2026-12-08, tâche `maestro-duplex-live11-custom-voices`,
Slice 02). La D04 du 27/11/2026 forçait la voix en `continuous_brain`. Elle devient :

| Composition (`assistant_voice_composition`) | Qui répond | Statut |
| --- | --- | --- |
| `duplex` — **défaut** | GPT-Live (`DEFAULT_LIVE_MODEL` = `gpt-live-1.1`) répond aux **réflexes** seulement (salut, accusé, clarification, reformulation sans fait nouveau, attente confirmée) ; **tout le reste** part au PA par la délégation client (`brain_orchestration=true`, § 5 bis). Le PA reste **le seul Core**. | [construit] [éprouvé sur faux] ; fournisseur réel : HV Windows |
| `continuous_brain` — retour arrière | personne d'autre que le PA : chaque phrase complète part à Core, la surface n'a aucun outil (§ 5) | [construit] [éprouvé] (Slice 06) |

L'invariant ne change pas : **un seul cerveau de fond** (le PA par Core). Aucun agent local n'est rouvert, la voie
spéculative / Back Brain locale reste refusée par Core (`409`), la délégation Voix → Back Brain reste composée à
`False`. Ce qui change : le modèle vocal peut dire un « bonjour » ou un « je transmets » sans passer par le PA.
Simple, Front Brain et Gemini Live restent refusés ; `continuous_brain` reste choisissable. Politique : `jarvis/runtime/assistant_containment.py`
(le mode vient toujours du résolveur unique). Inventaire ré-audité et **fermé** par la Slice 05, chaque ligne prouvée
par `tests/unit/test_symphonia_assistant_containment.py` (« preuve ») ; ré-audité sur la branche fusionnée (02 + 04 + 05)
par la Slice 06, qui ferme aussi la route Back Brain dans Core :

| Chemin local | Où | Fermeture (construite) | Preuve |
| --- | --- | --- | --- |
| Voix `legacy` : la surface Realtime répond elle-même, avec le catalogue d'outils Core et `claude_task` | `v2_config.VoiceArchitecture.LEGACY`, `runtime/realtime_tools.py` | jamais composée : la composition est **Duplex délégant au PA** (défaut) ou la compatibilité `continuous_brain` (catalogue vide), choisie par le seul réglage `assistant_voice_composition`, dans `voice_composition.resolve_voice_composition` → `assistant_containment.contained_voice_settings`, le seul point lu par la Voix, le Control Center, le graphe d'architecture et la bascule de Voix ; `voice_arch`, `voice_architecture` et `JARVIS_VOICE_ARCH` sont ignorés, jamais réécrits | `test_assistant_mode_composes_duplex_live_1_1_delegating_to_the_pa_by_default`, `test_continuous_brain_stays_selectable_as_the_rollback`, `test_containment_never_rewrites_the_stored_settings` |
| **Simple** — le modèle vocal converse lui-même avec outils | `voice_architecture.config` | jamais composé (même résolveur) ; le choix reste enregistré | idem (paramétré Simple, Front Brain, Duplex enregistrés) |
| **Duplex répondant seul** (`brain_orchestration=false` : voie spéculative locale ; ou Duplex local `gpt-live-1` enregistré) | `runtime/live_frontend_session.py`, `live_delegation.py` | la sélection Duplex du mode assistant est **construite** par `contained_voice_settings` (jamais lue des réglages) : `gpt-live-1.1`, `brain_orchestration=true`, `client_delegation=true`, `barge_in_decider=local` (le fil GPT-Live n'émet jamais `speech_started` : en `provider` aucune interruption n'aboutissait, 40/40 `barge_in_not_confirmed` du 11 au 12/12/2026 ; la preuve locale tranche, et la transcription des mots de la personne confirme aussi la coupure) ; `resolve_voice_composition` refuse une composition contenue sans orchestration (`assistant_mode_duplex_without_core`), `_run_voice_v2` le revérifie ; la session reçoit les règles de Maestro (`maestro.live.assistant.v2.3`, § 5 bis) | idem (Duplex `brain_orchestration: false` enregistré), `test_the_assistant_live_session_starts_on_live_1_1_with_the_maestro_rules` |
| Front Brain « Luna » (`front_brain`) | `domain/voice_architecture.py` | jamais composé ; le choix reste enregistré | idem |
| Une pile sans contrôles de sortie sémantiques (Gemini Live) | `app._run_voice_v2` | en `continuous_brain` (la seule composition qui lit la pile enregistrée) la Voix refuse de démarrer **avant d'ouvrir quoi que ce soit** (`assistant_mode_voice_stack_refused`, journal `voice.assistant_mode.stack_refused`) ; en Duplex la pile enregistrée n'est pas lue, la séance est GPT-Live | `test_voice_refuses_gemini_live_in_assistant_mode_before_opening_anything`, `test_duplex_ignores_a_stored_gemini_stack_it_never_uses` |
| `ClaudeGateway` vers l'agent du Control Center | `runtime/claude_gateway.py` | non construit (capture continue) ; garde explicite dans `_run_voice_v2` | même test (journal `voice.assistant_mode.contained`) |
| Délégation Voix → Back Brain (`voice.delegate->core.job`) | `runtime/back_brain_delegation.py`, `live_delegation.py`, `voice_surface.back_brain_delegation` | composée à `False` dans les deux compositions ; Simple / Front Brain ne sont pas composés, et Duplex ne délègue qu'en tour cerveau (`brain-turns`), jamais en tâche Back Brain | `test_assistant_mode_composes_duplex_live_1_1_delegating_to_the_pa_by_default`, `test_the_speculative_back_brain_path_stays_refused_by_core` |
| Tâche Back Brain créée dans Core (Claude / Codex local) : `POST /v1/conversations/{id}/back-brain/tasks` (Slice 06) | `protocol/server.py` | **`409 assistant_mode_local_brain_refused`** avant toute lecture du corps (aucun job, aucun tour réservé), journal `core.back_brain.assistant_mode_refused` ; le mode vient du composition root (`_run_core_v2`), par le même résolveur que `_brain_backend_from_env`. Lister, lire et annuler restent | `test_back_brain_protocol.py::test_assistant_mode_refuses_a_back_brain_task_before_reading_or_reserving_anything` ; [éprouvé] sur le Core lancé par `launch` |
| Bascule de Voix fantôme (identité publiée ≠ identité calculée) | `voice_switch.plan_voice_switch` | les deux côtés passent par le même résolveur ; l'identité Duplex du mode assistant porte l'identifiant des règles de Maestro (`MAESTRO_LIVE_PROMPT_ID`), donc diffère d'un Duplex local de même sélection ; changer `assistant_voice_composition` demande **une** bascule | `test_no_phantom_voice_switch_while_the_stored_choice_is_ignored`, `test_choosing_the_rollback_or_duplex_again_asks_for_exactly_one_voice_switch` |
| Agent local interrogé sans Core : `POST /api/agent/ask` (Core local, passerelle, panneau), `/api/agent/send` (« Message direct au brain »), `/api/agent/start`, `/api/agent/restart`, `/api/agent/console/open` (console Windows du CLI), `/api/agent/bindings/activate` (cerveaux de Board) | `runtime/control_center.py` | **`409 assistant_mode_local_brain_refused`** avant toute lecture du corps, journal `agent.assistant_mode_refused` ; l'agent local n'est **ni démarré ni adopté** au démarrage du Control Center (journal `agent.assistant_mode_skipped`) ; `/api/agent/kill` reste | `test_every_route_that_would_make_the_local_agent_answer_is_refused` |
| Choix du cerveau principal (`provider` « CLI du cerveau », `model` du cerveau Core) | `PATCH /api/brains/core/config`, `control_center_brain_config_panel.js` | descripteur `editable: false`, `locked_by: "assistant_mode"` et la raison ; écriture refusée **`423 brain_config_field_locked`** ; la fenêtre du cerveau l'affiche en lecture seule (rendu existant). `instructions` et `delegation` restent | `test_the_core_brain_picker_is_locked_with_its_reason` |
| `cli.agent`, `voice_arch`, `voice_architecture`, `voice.brain_compatibility` par `POST /api/settings` | `ControlCenter.save_settings` | un **changement** est refusé **`409 assistant_mode_setting_locked`** (en-tête `X-Jarvis-Error-Code`), rien n'est écrit ; renvoyer la valeur affichée et tout autre réglage restent acceptés | `test_changing_the_main_brain_or_the_voice_architecture_is_refused`, `test_saving_the_form_as_shown_is_accepted_and_other_settings_are_preserved` |
| `assistant_voice_composition` par `POST /api/settings` (champ plat) — **le seul choix de voix de ce mode** | `ControlCenter.save_settings`, `assistant_containment.parse_assistant_voice_composition` | écrit dans les deux modes (sans effet en mode local) ; `duplex` ou `continuous_brain` **exactement**, toute autre valeur **`400 assistant_voice_composition_invalid`** (en-tête `X-Jarvis-Error-Code`), rien n'est écrit, jamais corrigée en silence ; une valeur illisible écrite à la main fait refuser le démarrage de la Voix et apparaît comme `problem` dans `assistant_containment.voice_composition` | `test_the_assistant_voice_composition_is_writable_in_assistant_mode`, `test_an_unknown_assistant_voice_composition_is_refused_with_its_code`, `test_an_unknown_stored_composition_is_refused_never_coerced`, `test_a_hand_written_unknown_composition_is_shown_as_a_problem_not_hidden` |
| `JARVIS_AGENT_CLI` | `agent_settings.effective_agent_cli` | sans effet sur la réponse : il ne choisit que l'agent local, qui ne répond plus | — |
| Fenêtre de préparation « Bienvenue dans Maestro » : ligne « Claude, le cerveau de Maestro » (« Se connecter » ouvrait `claude auth login`, « Ouvrir la page d'installation »), comptée indispensable, qui grisait « Commencer » (manquait à l'inventaire ; revue de la Slice 07) | `domain/product_readiness.py`, `runtime/product_readiness.py`, `control_center_product_readiness.js` | **aucune ligne de cerveau local** : la CLI Claude n'est pas sondée ; la ligne indispensable « Symphonia, le cerveau de Maestro » la remplace et suit le bloc `assistant` de la même lecture `/v1/health` (relais `assistant_block_from_health`, comme `/api/status`) : `ready` Prêt avec le nom du PA, `connecting`/`reconnecting` En cours, `degraded` À faire avec la phrase `DEGRADED_MESSAGES` de la raison et « Vérifier à nouveau » seul ; `brain_install_guide`/`brain_sign_in` **`409 assistant_mode_local_brain_refused`** ; chapeau neutre (« Encore N étapes pour que Maestro soit prêt ») ; moteur et navigateur de rendu inchangés ; mode local inchangé | `test_product_readiness.py::test_assistant_mode_*`, `test_product_readiness_js.py::test_assistant_mode_headline_is_neutral_and_the_local_one_is_unchanged`, `test_product_readiness_browser.py::test_assistant_mode_offers_no_local_brain_and_starts_once_symphonia_is_ready` |

Le code `assistant_mode_local_brain_refused` (`LOCAL_BRAIN_REFUSED`) est dans le contrat typé (`jarvis/domain/symphonia_assistant.py`) : Control Center et Core renvoient le même. Le Tool Brain (décisions d'interface, éteint par défaut) n'est pas un cerveau qui répond : il reste. Les travaux de fond
de Core qui ne répondent pas à la personne (consolidation de la mémoire, enrichissement du contexte) restent. Les
réglages et effets de Jarvis restent ; seuls les contrôles qui contredisent le mode sont verrouillés (D06) :

| Surface | En mode assistant |
| --- | --- |
| Réglages › Avancé › Architecture & compatibilité | bandeau « Mode assistant Symphonia … » ; architecture versionnée et mode vocal historique désactivés (montrés, conservés) ; pile et modèle de compatibilité **laissés** : ce sont ceux de la voix en `continuous_brain` (OpenAI Realtime exigée) |
| Réglages › composition vocale du mode assistant | `GET /api/settings` et `/api/status` → `assistant_containment.voice_composition` : `{setting, value, stored, default, writable, problem, choices[{id, label, description, live_model?}]}` et `assistant_containment.voice_architecture` = composition effective (`null` si illisible). **Aucune interface en Slice 02** : la Slice 04 la rend |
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

**[construit]** Une seule tâche de supervision (`SymphoniaConnection._supervise`) fait avancer la connexion : un cookie
valable, puis une Maestro Session (`client.instance_id` = `jvi_` + 16 hexadécimaux, tiré pour chaque processus Core),
puis le long-poll (`wait` 25 s, délai client `wait` + 10 s) qui renouvelle le bail. Détails fixés :

- `attempts` compte les échecs depuis le dernier `ready` (remis à 0 en `ready`) et sert d'indice de palier :
  `next_attempt_at` = maintenant + `backoff_delay(attempts, RETRY_POLICY[raison])` ; la politique `credential` ne
  compte pas ses relectures locales ;
- en `reconnecting`, le premier ré-enregistrement part aussitôt, les suivants aux paliers 1, 2, 4… s, bornés par la fin
  de la fenêtre de 10 s ; au-delà, `degraded` avec la dernière raison connue (souvent au 6e essai, donc un prochain
  essai vers 30 s) ;
- toute perte efface la session publiée : `session_id` vaut `null` hors de `ready` ; le PA déjà résolu reste dans
  `pa` pendant une dégradation (fixture `assistant_status_degraded.json`) ;
- `since` est l'instant du dernier changement d'état **ou** de raison ; `message` n'est rempli qu'en `degraded` ;
- un tour qui apprend quelque chose de la connexion (cookie refusé, session inconnue à l'envoi, PA indisponible,
  écho absent) le lui signale (`report`) : même réaction que si la supervision l'avait vu, et le long-poll en vol est
  interrompu pour que la reprise commence tout de suite.

**[construit, Slice 06] Le PA change sur la page Home.** La sélection du PA est celle de Symphonia, relue par le serveur
à chaque envoi : un tour part toujours vers l'agent sélectionné. La réponse de la dispatch nomme l'agent qui sert le tour
(`agent_id`, contrat Symphonia § 6.1) ; s'il n'est plus celui de l'enregistrement, Core ré-enregistre **après** ce tour
(remplacement, même `instance_id`, jamais en plein run) et publie le nouveau `pa` (`refresh_assistant`, journal
`pa_changed`). Le tour qui a révélé le changement est donc encore annoncé sous l'ancien nom (« Demande transmise à … »,
étiquette de la bulle) ; le suivant porte le bon. Les bulles déjà affichées prennent le nom courant (la page n'attribue
pas un nom par message).

**[éprouvé, Slice 06]** Displayer arrêté : `reconnecting` (essais 2 à 5) puis `degraded` `symphonia_unreachable` au
6e essai, en 9 s, rouge persistant sur la page (puce, compte à rebours), dans `/api/status` et dans `--state-file` ; un
tour écrit et un tour vocal ont reçu la phrase d'erreur, aucun agent local n'a été lancé ni appelé. Displayer relancé :
`ready` au palier suivant (19 s), même cookie, nouvelle Maestro Session, tour suivant servi. Changement de PA sur la page
Home (« Board Chief » → « Wilson PA ») suivi après le tour qui l'a révélé.

La table complète code → réaction est `classify_refusal` ; la règle de lecture d'une erreur (code de premier niveau,
sinon `error.code`, sinon `http_<statut>`) est `refusal_from_payload`. `details` n'est jamais prononcé ni journalisé
en entier (il peut porter une trace du serveur). La réaction `reregister` (session inconnue ou expirée) passe par
`reconnecting` sans dégrader ; `ignore` (résultat d'action tardif) se journalise seulement.

## 5. Un tour en mode assistant (Slice 02) — [construit] [éprouvé]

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
3. Sondage `GET …/messages/<turn_id>` : le premier **tout de suite** après l'envoi confirmé, puis toutes les
   `TURN_POLL_INTERVAL_S` (1 s) — dormir avant le premier ajoutait jusqu'à une seconde à une issue déjà prête
   (handoff `maestro-latency-navigation-home-app-store`, PM-D3 ; le fil reste « about once a second »). Pour un tour
   plus long qu'une seconde la phase des sondages suivants est inchangée : l'attente due au sondage reste de 0 à
   1 s (0,5 s en moyenne). `TurnOutcome` :
   `done` → `COMPLETED` + `SPEECH` du texte `message.content` (rien n'est dit s'il est vide) ;
   `failed` → parole d'erreur + `FAILED` `symphonia_turn_stopped` (`assistant_turn_stopped`) ou `symphonia_turn_failed`
   (le `error.code` du serveur va au diagnostic, jamais dans la parole) ; `turn_not_found` → `symphonia_turn_lost`.
4. Délai : `JARVIS_BRAIN_TIMEOUT_S` (défaut 600 s, comme aujourd'hui) → arrêt demandé, `symphonia_turn_timeout`.
5. Annulation par Core (`CancelledError`, nouvelle prise de parole) : `POST …/stop` `TurnStop(conversation, turn_id)`
   borné à `STOP_TIMEOUT_S` (3 s), protégé de l'annulation, puis l'annulation est relancée. Le `turn_id` garantit que
   Jarvis n'arrête jamais un tour tapé sur la page Home.
6. Un tour `addressing = uncertain` (mode continu) **n'est pas transmis** en V1 : Symphonia n'a pas de convention
   « pas pour moi », le PA répondrait à une phrase captée à côté. **[construit, décision Humain D8 du 2026-12-01]**
   Mais il n'est plus perdu en silence : le backend le **met de côté** (`BrainTurnResult(set_aside=
   TurnSetAside.ADDRESS_UNCERTAIN)`, `COMPLETED` sans parole ni résumé), trace `info`
   `core.brain.symphonia.uncertain_dropped` (`code: address_uncertain`) ; Core consigne `brain.turn.set_aside`
   (journal `core.brain.turn_set_aside`), et le Chat du Control Center **montre** la phrase entendue dans une bulle
   discrète avec, sous la suite, un seul avis « Je n'étais pas sûr que vous me parliez — commencez par « Maestro ». »
   ([chat.md](chat.md), *Projection* et *Panel*). Jamais dit à voix haute, jamais un toast : une bulle par phrase, un
   avis par suite. Cas d'origine (Slice 08) : « Ouvre Work, s'il te plaît. » dit plus de 30 s après la dernière parole
   de Maestro. La personne se fait entendre en disant le nom (règle du nom, *adresse*, plus haut). Limite : le Chat
   ne lit rien panneau fermé ; l'avis s'y trouve à l'ouverture. (Question ouverte pour une V2 : porter l'adressage.)
7. Pièces jointes (`turn.attachments`) : non transmises en V1 ; trace `warning`
   `core.brain.symphonia.attachments_dropped`.
8. **[construit, décision de la Slice 02 à confirmer]** Un tour que Core ouvre lui-même (`source = system` : réveil
   d'un travail de fond, rappel d'agenda) **n'est pas transmis** en V1 : son texte est une consigne interne de Jarvis,
   jamais une parole de la personne, et il s'écrirait comme un message de la personne dans la conversation Home du PA.
   Le tour se solde `COMPLETED` sans parole, trace `info` `core.brain.symphonia.system_turn_dropped`. Conséquence : en
   mode assistant, ni les rappels d'agenda proactifs ni les réveils de travail de fond locaux ne parlent. **Seule
   exception** : l'accueil de lancement (point 9).
9. **[construit] [éprouvé en test] Le tour d'accueil** (tâche maestro-hands-welcome-open-pages, Slice 03, contrat C2 ;
   ouverture côté Voix et Core : § 9.5). Un tour `source = system` dont la corrélation est `greeting:<launch_id>`
   (`greeting_launch_id`, forme exacte `jvl_` + 16 hexadécimaux) part au PA par la **même** route de tour, avec le
   champ additif `kind: "greeting"`, un message **vide** et la clé `jarvis:greeting:<launch_id>`
   (`TurnDispatch.for_greeting` ; fixture partagée `turn_dispatch_greeting_request.json`, aller-retour à l'octet) : le
   texte interne du tour de Core n'est jamais transmis, c'est Symphonia qui donne au PA la consigne d'accueil. Sans
   `kind`, un tour reste exactement celui d'avant (la fixture `turn_dispatch_request.json` ne gagne aucun champ).
   Sondage, rejeu, ré-enregistrement, arrêt : ceux d'un tour ordinaire. `ACCEPTED` « Accueil demandé à <nom du PA>. »,
   puis `COMPLETED` + `SPEECH` de la réponse du PA : **dite** si une séance vocale écoute, **écrite** au Chat comme
   une bulle du PA ; jamais de bulle de la personne (un tour système n'est pas un `user.transcript.accepted`,
   `docs/chat.md` › *Projection*). Accueil non abouti (pas prêt, refus du serveur, échec du PA) : **rien n'est dit ni
   écrit** — personne n'a rien demandé, une phrase d'erreur à l'ouverture serait du bruit — mais un `FAILED` sans
   texte (Core ne prononce rien sans texte rédigé) et une ligne `greeting_failed` avec le code : `warning`, ou `info`
   pour `409 maestro_greeting_already_sent` (Symphonia a déjà accueilli cette Maestro Session : un fait). Un refus de
   genre (`400` d'un serveur d'avant C2) ne dégrade pas la connexion. Tests :
   `test_symphonia_assistant_contract.py` (fixture, refus `greeting_message_not_empty`, `turn_kind_unknown`),
   `test_symphonia_brain_backend.py` (`…greeting…`), faux serveur (`greeting_script`, `greetings`, refus C2).

Les marqueurs propres à l'agent du Control Center (`[pas-pour-moi]`, reformulations retirées / redites) ne
s'appliquent pas : le PA ne les connaît pas.

**[éprouvé, Slice 06]** Tour écrit dans le Chat du Control Center → Core → Displayer → PA → bulle du Chat signée du nom du
PA ; tour vocal par le vrai runtime de Voix (`PersistentVoiceRuntime` en `continuous_brain`, son pont Realtime et son
ordonnanceur de parole abonné à `/v1/events`), dont seuls le mot d'éveil, le micro, la transcription et la synthèse du
fournisseur étaient les doubles du profil `virtual` du Test Lab : la réponse du PA est arrivée à `speak_reserved` (la
demande de synthèse). L'audio réel reste une vérification humaine.

Détails fixés par l'implémentation :

- **Événements** : `ACCEPTED` → `COMPLETED` + `SPEECH` (genre `public_answer_kind`, celui du backend du Control
  Center : une seule phrase interrogative = `question`) ; ou `SPEECH` (`error`) → `FAILED`. Un tour refusé avant
  l'envoi (pas prêt) n'a pas d'`ACCEPTED` : rien n'a été « transmis ». Un tour `uncertain` n'émet **aucun** événement
  et rend `COMPLETED` sans résumé, marqué `set_aside` (point 6).
- **Refus propre au tour** : un 4xx dont le code n'est pas dans la table de `classify_refusal` (`empty_message`,
  `invalid_request`…) donne `symphonia_turn_refused` **sans** dégrader la connexion. Un refus de la table (cookie,
  accès, protocole, PA, 5xx) dégrade la connexion **et** échoue le tour avec la classe `NOT_READY_FAILURE` de sa raison.
- **Sondage** : une coupure (transport, 502/503/504 sans code) est tolérée pendant `RECONNECT_WINDOW_S` (le tour
  continue chez Symphonia) ; au-delà, `symphonia_unreachable`. Chaque sondage est borné par ce qui reste du délai du
  tour.
- **Annulation avant l'envoi confirmé** (pas de `turn_id`) : aucun arrêt n'est demandé — un arrêt sans `turn_id`
  pourrait viser un tour tapé sur la page Home ; une trace `warning` `turn_cancelled` le dit. Une seconde annulation
  pendant l'arrêt le laisse finir en tâche de fond (borné à `STOP_TIMEOUT_S`, attendu par `close()`).

## 5 bis. Un tour vocal en Duplex : GPT-Live réflexe, le PA seul Core — [construit] [éprouvé sur faux] (D04 révisée, tâche maestro-duplex-live11-custom-voices, Slice 02)

> **Statut du défaut (2026-12-09).** Duplex GPT-Live 1.1 est la composition par défaut du mode assistant, **livrée
> sous réserve de la recette Windows** (HV-05-00 à HV-05-09, `scripts/maestro_duplex_recette.py`) : rien n'est
> confirmé contre le vrai fournisseur tant qu'elle n'est pas passée. Le retour arrière « Continu » reste à un clic.

```
 micro ⇄ GPT-Live 1.1 (session Live, règles maestro.live.assistant.v2.3)
            │  réflexe (salut, accusé, clarification…) ─► parlé tout de suite ─► trace locale `voice.live.exchange` (Q3)
            │  session.delegation.created {id}
            ▼
 LiveFrontendSession._observe ─► LiveDelegationController.offer   (dédup par (session, delegation_id))
            │  flush des observations, grâce de 0,4 s, demande accumulée
            ▼
 LocalCoreClient.submit_brain_turn(content, correlation = live:<conversation>:<delegation>, source=realtime)
            ▼  POST /v1/conversations/{id}/brain-turns
 Core : BrainOrchestrator.submit ─► SymphoniaPersonalAssistantBrainBackend.run_turn ─► Symphonia (le PA, § 5)
            ▼  brain.speech.requested (même correlation)
 SpeechScheduler ─► LiveFrontendSession.speak ─► session.commentary.append {delegation_id}
            ▼
 GPT-Live dit la réponse du PA (paraphrasée, jamais complétée)
```

Le Speech Brain (maestro-brains-v1, Slice 03) emprunte les mêmes deux canaux, sans délégation : ses publications
`silent_context` entrent en `session.thinking` (`append_briefing`, rien n'est dit), ses `speak` en
`session.commentary` encadré (« avec tes propres mots », « mot pour mot » pour le seul verbatim), et chaque séance
GPT-Live neuve démarre avec son briefing permanent (`speech_briefing` du contexte). Les réflexes restent locaux : ce
que Voice dit et entend repart à la Speech Projection (observations), jamais au PA. Détail :
[maestro-brains.md](maestro-brains.md) § Pont Voice / Speech.

**Tour délégué.** `LiveFrontendSession._observe` remet chaque `session.delegation.created` à
`LiveDelegationController.offer` (`jarvis/runtime/live_delegation.py`) : un événement répété pour le même
`delegation_id` ne crée **aucun** second tour (trace `duplicate`) ; sinon une tâche `_dispatch_brain_turn` écrit les
observations au registre vocal de Core, attend la fin de la transcription (`TRAILING_GRACE_S`), lit la demande
accumulée et la soumet **une fois** par `submit_brain_turn` (`source="realtime"`, `addressing="addressed"`,
`provider_item_id` = la délégation). La corrélation `live:<conversation>:<delegation>` est déterministe : un rejeu
reste un doublon pour Core (`duplicate=true`) et pour Symphonia (`client_request_id` `jarvis:live:…`). C'est la même
porte d'entrée que `continuous_brain` (`brain-turns`), donc le même orchestrateur et le même PA (§ 5) : rien de
nouveau côté Core ni côté Symphonia. Une demande vide n'est jamais soumise (`empty_request`).

**Demande gardée jusqu'à sa délégation.** La demande accumulée n'est close que par la délégation qui la porte (ou la
fin de séance), jamais par un silence : une pause de la personne > `REQUEST_STALE_GAP_S` (8 s) après un réflexe du
modèle (« D'accord ») ne l'efface plus (2026-12-11 : « …la page des agences s'il te plaît » perdue, la délégation ne
portait que le « C'est fait » fantôme, et le PA reprenait un vieux sujet). Une délégation porte donc tout ce qui a été
dit depuis la précédente, borné par `MAX_REQUEST_DELTAS` / `MAX_REQUEST_UTF8` (le plus ancien d'abord) : mieux vaut une
phrase de trop que la demande perdue. Trace `voice.live.request_boundary` : `decision` = `kept_over_model_speech`
(pause courte) ou `kept_after_gap` (pause > seuil ; l'ancienne décision `expired` n'existe plus).

**Retour.** La réponse du PA revient par `brain.speech.requested` → SpeechScheduler (sa politique de présentation,
de péremption et d'abandon est celle de `continuous_brain`) → `LiveFrontendSession.speak` → `session.commentary.append`
portant **le `delegation_id` de la délégation**, comme le demande le contrat fournisseur (« include it unchanged in
updates about this task »), découpée en segments de 450 octets. Une parole dont la corrélation n'est pas une
délégation de **cette** séance (accueil § 5.9, annonce § 7 bis, réponse d'avant une reconnexion) part en contexte de
session (`delegation_id: null`), comme avant.

**Panne.** Si Core ne prend pas le tour, GPT-Live le dit et rien n'est simulé : un `commentary.append` sur **cette**
délégation porte `UNAVAILABLE_NOTICE` quand l'échec est certain (Core a répondu un statut HTTP — `503 core_stopping`,
`4xx` — ou la connexion a été refusée ; aussi un échec avant l'envoi) ou `UNCERTAIN_NOTICE` quand l'issue est
inconnue (délai, connexion perdue après l'envoi : « on ne sait pas si la demande lui est parvenue »). Une panne
**du PA** (Symphonia injoignable, PA indisponible) est déjà dite par Core : parole d'erreur `DEGRADED_MESSAGES` (§ 5,
point 1), relayée comme toute réponse.

**Reconnexion.** Une nouvelle séance GPT-Live garde la même conversation Core (`conversation_id` de la Voix), donc
la même Maestro Session et le même fil du PA. Le tour d'une séance fermée continue chez le PA ; sa réponse est dite
par la séance suivante, en contexte de session (la nouvelle séance fournisseur ne connaît pas l'ancienne délégation).
Une délégation dont la séance s'est fermée **avant** l'envoi n'est jamais soumise.
Une délégation **sans demande** (aucune transcription reçue) n'est jamais soumise au PA : GPT-Live reçoit sur cette
délégation `NOT_HEARD_NOTICE` (« La demande n'a pas été entendue… il faut la répéter. »), une seule fois même si
l'événement est répété, et les règles de Maestro lui font demander à la personne de répéter (traces `empty_request`,
puis `empty_request_notice_appended` / `_unconfirmed` / `_failed`).

**Interruption et correction.** GPT-Live n'a pas d'annulation de délégation ; couper la parole de Maestro coupe
l'audio (verrou `suppress_playback_until_session_end`), pas le travail du PA. En Duplex la personne peut parler
pendant que le PA travaille (c'est le but) : le pont ne pose donc pas de « cerveau qui tient la main » et n'abandonne
pas le tour délégué sur une reprise de parole. Une correction (« non, plutôt… », « annule ») est elle-même déléguée
(règles ci-dessous) et devient un tour du PA dans le même fil. Une réponse dont la corrélation a été abandonnée par
l'ordonnanceur n'est jamais dite (`turn_abandoned`, même règle qu'en `continuous_brain`).

**Politique des règles (prompt).** `jarvis/domain/live_prompt.py` : `MAESTRO_LIVE_OPERATING_RULES`
(`maestro.live.assistant.v2.3`, programme `voice.duplex.openai.assistant.session` de `prompt_catalog`, cible
`compatibility = "symphonia_assistant"`) ; le mode local garde `jarvis.live.duplex.v4`. Maestro, en français ;
**réflexes permis** : saluer, accuser réception, poser **une** question de clarification, reformuler ce qui a déjà été
dit ou reçu en commentary sans rien ajouter, dire qu'une demande déléguée attend la réponse ; **délégation
obligatoire** : données privées, état du monde, toute action, outils, calcul ou raisonnement, demande incertaine,
correction ou annulation d'une demande ; jamais un fait, un résultat ou une confirmation qui n'est pas arrivé par un
`commentary.append`, jamais « c'est fait » sans lui ; indisponibilité dite telle quelle ; demande non entendue :
la faire répéter, puis déléguer la demande répétée. L'ajout de la personne
(`live.duplex.addition`) reste appliqué après. **Un prompt est probabiliste** : il réduit les réponses de fond
autonomes, il ne les empêche pas. Les gardes sont la voie de délégation, le refus par Core de toute voie locale
(§ 3) et les traces qui rendent une réponse non déléguée visible.

**Speech possède la voix (tâche `maestro-speech-owns-voice`, Slice 05).** Quand Speech est liée et que le tour est rendu
`speech_owned`, le PA ne parle plus : la délégation reçoit un acquittement neutre (contexte discret), au plus deux accusés
réflexes sans contenu (1,2 s, 10 s), puis le briefing de Speech ; Live ne reçoit aucun texte de Task. Règle et journal :
[maestro-brains.md](maestro-brains.md) § Speech pour tout. Non liée : tout ce qui précède reste comme décrit.

**Traces (évidence pour la Slice 05).**

| Ligne | Quand | Champs |
| --- | --- | --- |
| `voice.live.delegation` `offered` | délégation reçue | `delegation_id`, `correlation_id`, `offset_ms`, `path=brain_turn`, `session_id`, `conversation_id` |
| `… duplicate` | même délégation revue | `delegation_id` |
| `… brain_turn_submitted` | tour accepté par Core | `correlation_id`, `request_chars`, `submit_ms` (délégation → accusé de Core) |
| `… pa_result` | première parole de Core pour ce tour | `pa_result_ms` (délégation → réponse du PA), `speech_kind`, `delegation_scoped` |
| `… first_audio` | premier audio audible après la délégation (`phase=ack`) puis après la réponse (`phase=result`) | `first_audio_ms`, `inferred: true` (le fil ne relie pas l'audio à une délégation) |
| `… rejected` / `core_stopping` / `submission_unknown` (`warning`) | Core n'a pas pris le tour | `http_status`, `code`, `exception_type`, `certain` ; puis `unavailable_notice_appended` / `_unconfirmed` / `_failed` |
| `… empty_request` (`warning`) | aucune demande à envoyer : aucun tour, avis `NOT_HEARD_NOTICE` sur la délégation | `delegation_id` ; puis `empty_request_notice_appended` / `_unconfirmed` / `_failed` |
| `voice.live.exchange` | fin d'un échange (la personne reparle après Maestro, un commentary va être dit, fin de séance) | `kind` (`reflex`, `delegated`, `relayed`, `unanswered`, `spontaneous`), `answered_without_delegation`, `reflex_count` (compteur de la séance), `delegation_ids`, `user_text`, `model_text` (bornés à 2 000 caractères), `response_ms`, `first_audio_ms`, `duration_ms` |

`voice.live.exchange` porte le texte des deux côtés **quel que soit `JARVIS_VOICE_TRACE_TEXT`** (qui garde sinon le
texte généré hors du journal) : la décision Q3 fait de cette trace locale le seul endroit où une réponse réflexe est
gardée et peut être jugée, et elle ne quitte jamais le poste. Q3 : un échange `reflex` **ne part pas au PA** ; il reste dans le journal local et, comme toute la transcription, dans
le registre vocal de Core (`VoiceObservationDispatcher`). Aucun faux message de la personne n'est jamais injecté au
PA. Un `reflex` ou `spontaneous` dont le texte affirme un fait est exactement ce que la Slice 05 doit chercher.

**Veille et coût.** GPT-Live sur WebSocket **n'a pas de veille fournisseur** : une séance ouverte est facturée en
actif, **0,05 $/min** (tarif public du 2026-12-08 ; 0,02 $/min en standby n'existe qu'en WebRTC, hors périmètre).
En mode assistant, le minuteur de Maestro (`maestro_sleep_timeout`, 300 s par défaut) remplace l'IDLE Duplex (10 s)
pour que la personne n'ait pas à redire « Maestro » ; la séance se ferme donc au plus tard **5 minutes** après le
dernier mot (≈ 0,25 $ par séance laissée ouverte), puis au point sûr suivant (`IDLE_SAFE_POINT_MAX_S`). « Jamais »
(`0`) ne vaut pas pour une séance Live : elle retombe sur 300 s (`assistant_containment.live_session_close_after`).
Trace `voice.assistant_mode.sleep_timer` : `sleep_after_s` (réglage), `session_close_after_s` (effectif),
`engagement_window_s`, `composition`, `replaced_live_idle_timeout_s`, `live_standby: false`, `capped_never`.

**Retour arrière.** Dans la page, en un clic : **Réglages › Personnalisation › Voix & transcription**, en tête du bloc
« Voix de Maestro (GPT-Live) », contrôle « Composition de la voix » (montré en mode assistant seulement). Le même
contrôle est aussi dans **Avancé & Diagnostics › Architecture & compatibilité** (surface d'opérateur, cachée par
certaines éditions) : une seule implémentation, `JarvisVoiceProfiles.createComposition`
(`control_center_voice_profiles.js`), montée aux deux endroits. Deux options décrites par le serveur
(`assistant_containment.voice_composition.choices`), « Duplex GPT-Live (par défaut) » et « Continu (retour arrière) »,
en contrôle segmenté (`aria-pressed`), la phrase de l'option choisie dessous. Le choix s'enregistre **tout de suite**
(pas de pied « Enregistrer ») : `POST /api/settings` `{"assistant_voice_composition": "continuous_brain"}`, seul champ
envoyé ; le Control Center écrit le réglage, `plan_voice_switch` demande **une** bascule de Voix, qui redémarre en
`continuous_brain` (§ 5), et le contrôle dit « Bascule demandée : la voix de Maestro redémarre » (`voice.switch.pending`).
Sous Continu, le bloc voix dit que les voix originales sont inactives. Choisir Duplex revient au défaut. Une valeur
enregistrée illisible s'affiche comme problème, sans option pressée ; en choisir une la répare (depuis une valeur
illisible la Voix ne démarrait pas : aucune bascule n'est demandée, elle prend la composition à son prochain
démarrage, ce que le contrôle dit). Simple et Front Brain restent verrouillés (fieldset désactivé dans Avancé). Sans
Control Center : écrire la même clé dans `control-center-settings.json` et relancer la Voix. Rien d'autre n'est
réécrit. Preuve : `tests/unit/test_voice_profiles_settings_browser.py::test_assistant_mode_composition_in_the_voice_block_and_in_advanced_saves_at_once`,
`tests/unit/test_control_center_voice_profiles_js.py` (rendu du contrôle).

**Démarrage.** `app._run_voice_v2` n'accepte en mode assistant que Duplex (orchestration cerveau, délégation client,
pas de délégation Back Brain) ou `continuous_brain` ; journal `voice.assistant_mode.contained` : `composition`,
`live_model`, `brain_orchestration`, `back_brain_delegation`, `configuration_id`, `stored_composition`. (La Slice 02 a
aussi corrigé un `UnboundLocalError` : la ligne `voice.assistant_mode.sleep_timer` était émise avant que `journal`
n'existe, ce qui empêchait la Voix de démarrer en mode assistant depuis le 2026-12-07.)

**Preuves.** `tests/integration/test_maestro_duplex_delegation.py` (vrai Core, vrai protocole, vrai backend PA contre
le faux Symphonia, faux fil GPT-Live) : règles de Maestro sur 1.1, salut réflexe (rien au PA, trace locale),
question privée et demande d'action (un tour PA, réponse sur la même délégation, rien avant le résultat),
clarification, délégation répétée, panne de Core (503, refus, délai incertain), reconnexion (même fil PA), accueil
du PA en Duplex, voie spéculative `409`, réponse d'un tour abandonné jamais dite ; `tests/unit/test_live_exchange_trace.py` ;
`tests/unit/test_symphonia_assistant_containment.py` (composition, réglage, démarrage et minuteur).
**Non prouvé ici** : le comportement du vrai GPT-Live 1.1 (taux de délégation, respect de la liste des réflexes,
paraphrase des commentary, append portant un `delegation_id` sur le vrai fil) — recette Windows (L1), Slice 05.

**Convergence des deux compositions (Slice 05).** `tests/integration/test_maestro_assistant_convergence.py` passe la
**même** liste de tâches françaises dans Duplex 1.1 et dans `continuous_brain`, contre le même Core en mode assistant
et le même faux PA : salut, question privée, demande d'action, correction en cours de phrase, silence, panne du PA,
parole simultanée, voix changée. Côté `continuous_brain`, c'est le vrai `PersistentVoiceRuntime` (pont, ordonnanceur
de parole) sur un faux fil Realtime. Résultat sur faux (2026-12-09) :

| Tâche | Tours PA Duplex | Tours PA Continu | Ce qui est dit |
| --- | --- | --- | --- |
| salut | 0 (réflexe) | 1 | Duplex : la réponse de GPT-Live seul ; Continu : la réponse du PA |
| question privée, action, correction, voix changée | 1 chacune | 1 chacune | la réponse du PA, une fois ; le PA reçoit la même demande entière dans les deux |
| silence (délégation sans mots / transcription vide) | 0 | 0 | Duplex : `NOT_HEARD_NOTICE` une fois ; Continu : rien |
| panne du PA | 1 | 1 | « L'assistant de Symphonia n'a pas pu traiter la demande. », rien d'autre |
| parole simultanée (« Attends. » pendant la réponse) | 0 | 0 | Duplex : la réponse reste donnée à GPT-Live (le fournisseur gère la coupure) ; Continu : lecture coupée (`response.cancel` + `conversation.item.truncate`), interjection écartée (`short_near_playback`) |

Une seule Maestro Session de bout en bout dans les deux, bascule de voix comprise ; aucune action exécutée, aucune
confirmation avant le résultat. Voix changée : Duplex fait **une** bascule et rouvre GPT-Live 1.1 avec
`{"id": "voice_…"}` et la note après les règles ; `continuous_brain` n'en fait aucune. Les champs de timing (`submit_ms`,
`pa_result_ms`, `first_audio_ms` `ack`/`result`, `response_ms` des réflexes ; côté Continu `voice.latency.
brain_turn_accepted` et `first_brain_audio`) existent et s'ordonnent ; leurs valeurs viennent d'une horloge de test et
**ne mesurent aucune performance**. `JARVIS_CONVERGENCE_REPORT=<fichier>` écrit le relevé.

**Recette fournisseur réel.** `scripts/maestro_duplex_recette.py`, lancé sur le PC Windows (seul poste avec une clé) :
séance 1.1 et écho du modèle, délégation client répondue en segments `commentary` sur le `delegation_id`, voix
`{"id"}` et note, écoute sans audio d'entrée, voix inconnue et reprise ; une voix de démonstration créée seulement
avec `--create-voice`, jamais deux fois. Mode d'emploi et validation humaine :
`tasks/maestro-duplex-live11-custom-voices/slices/05-final-e2e/RUNBOOK.md` (tant que la tâche est ouverte).

**Dépannage.**

| Symptôme | Cause | Remède |
| --- | --- | --- |
| La Voix ne démarre pas, « clé du fournisseur vocal manque » | aucune clé OpenAI | Réglages › Connexions › Fournisseurs (édition complète : Plugins & MCP) |
| Création d'une voix refusée en 403 | organisation en Zero Data Retention ou clé sans accès aux voix | autre organisation ; les séances et l'écoute restent possibles avec une voix intégrée |
| Voix choisie non entendue, ligne « refusée » dans le bloc voix | voix supprimée ou d'une autre organisation : la séance a rouvert avec la précédente (`voice.live_voice.refused`) | choisir une autre voix ou la recréer |
| Séance fermée aussitôt, « unexpected Live model » | l'écho `session.started` n'est ni le modèle demandé ni un instantané daté de lui | revenir à « Continu » ; signaler l'écho exact (recette, étape `session`) |
| « L'assistant est indisponible » / « on ne sait pas si la demande lui est parvenue » | Core ou Symphonia injoignable | comportement voulu : rien n'est simulé ; vérifier Symphonia |
| Une question privée reçoit une réponse sans tour PA | GPT-Live n'a pas délégué (règle probabiliste) | trace `voice.live.exchange` `reflex` qui affirme un fait : à signaler ; retour arrière « Continu » si répété |

**Limites connues.** La délégation est une décision du modèle, renforcée par les règles, jamais garantie ; GPT-Live
n'a pas d'annulation de délégation (couper la parole coupe l'audio, pas le travail du PA) ; une séance WebSocket
ouverte est facturée en actif (≤ 5 min après le dernier mot) ; les voix originales n'existent qu'en Duplex ; aucune
liste ni suppression de voix chez le fournisseur (l'inventaire est local) ; les timings réels ne sont connus qu'après la
recette Windows.

**Voix de Maestro en Duplex.** La session GPT-Live prend la sélection Live (`live_voice` : voix intégrée ou voix
originale créée par Prompt-to-Voice) ; sa description entre dans les instructions comme note d'interprétation, après
les règles de Maestro et sans autorité sur elles. Changer de voix rouvre la session (bascule de Voice, même Core,
même fil PA) ; une voix refusée par le fournisseur rend la main à la précédente. Le retour arrière `continuous_brain`
garde la voix partagée intégrée : une voix originale ne lui parvient jamais. Contrat complet, API et recette :
[voice-profiles.md](voice-profiles.md).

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
| `next_notices` | **fournie** (annonces du PA, § 7 bis) | les annonces que le long-poll remet sont dites par la voie des relais de Core (`announce_notice`) |
| `attach_diagnostics` | fournie | journal de Core |
| `attach_core_tools` (Slice 04, sondée après `attach_diagnostics`) | fournie | le `CoreToolRouter` de Core : manifeste et exécuteur des capacités locales (§ 10) |
| `observe_interaction_mode` | **absente** | le mode d'interaction n'est pas transmis au PA en V1 |
| `run_turn_with_context` (`ContextAwareBrainBackend`) | **absente** en V1 | Core appelle `run_turn(turn, state, emit)` ; le contexte de travail local ne part pas |
| `base_url` (journal de démarrage de `app.py`) | fournie : l'origine Symphonia | la ligne « Cerveau relié… » nomme Symphonia |
| `close()` | fournie | ferme le long-poll, tente `…/close` (borné), ferme la session HTTP |

**[construit]** La Slice 02 prouve que Core démarre et sert sans les capacités absentes
(`test_a_real_core_serves_a_text_turn_through_the_pa_without_the_local_capabilities` : vrai `JarvisCoreApplication`,
`board_host` absent — la boucle des relais existe depuis les annonces du § 7 bis —, tour écrit par la vraie route `brain-turns`). Aucun changement de Core
n'a été nécessaire : chaque capacité était déjà sondée par `getattr`. Deux capacités propres au mode assistant
s'ajoutent, sondées de même par le composition root (`_run_core_v2`) : `start_connection()` (après `core.start()`) et
`assistant_status()` (lu par `/v1/health`).

## 7 bis. Annonces du PA : ce qu'il dit sans qu'on le lui demande — [construit] (tâche maestro-barge-in-and-sleep-timer)

Le PA confie une action longue à un sous-agent, répond tout de suite, puis, la mission rendue, Symphonia le réveille et
son compte rendu arrive par le long-poll que Core tient déjà : clé optionnelle `announcements` de
`GET …/actions?wait=` (contrat Symphonia `docs/concepts/maestro-interface.md` § 6.5 ; fixture copiée à l'octet
`tests/fixtures/symphonia_assistant/actions_poll_response_announcement.json`, épinglée par l'aller-retour de
`test_symphonia_assistant_contract.py`). Protocole 1 inchangé : sans annonce la clé est absente.

| Étape | Où | Règle |
| --- | --- | --- |
| Lecture | `ActionsPoll.from_payload` (`Announcement`, objet fermé) | clé absente tolérée ; une annonce hors forme est écartée **seule** (`announcement.rejected`), jamais le long-poll ni la connexion ; un `kind` inconnu se dit comme `delegated_mission_report` |
| Dédoublonnage | `SymphoniaConnection._receive_announcements` | par `announcement_id` (256 derniers) : une remise répétée n'est pas redite (`announcement.duplicate`) |
| Attente d'un tour | `SymphoniaPersonalAssistantBrainBackend.next_notices` | tant qu'un tour de la personne est en vol chez le PA (`run_turn`), l'annonce attend (`announcement.held`), puis passe juste après sa réponse — sauf une annonce `interrupt: true`, jamais retenue (§ 7 ter) |
| Parole | boucle des relais de Core (`v2_app._brain_notice_loop` → `BrainService.announce_notice`) | une parole `result` du cerveau, la même voie qu'une réponse de tour : l'ordonnanceur de la Voix ne parle pas par-dessus la personne, la garde et la dit dès qu'elle se tait ; la voix de la personne la coupe comme une réponse (le reste est abandonné) ; un tour écrit au Chat reste muet (porte `text_channel`) |
| Voix au repos | `CompletionWatcher` (`is_task_completion_speech`) | une annonce rouvre la séance comme une fin de tâche (`activate(trigger="completion")`) ; sa parole remet Maestro en écoute active, minuteur de veille réarmé à la fin ([voice-lifecycle.md](voice-lifecycle.md)) |
| Jamais un tour | — | rien n'est renvoyé au PA (le tour Core n'envoie que `turn.text` ; une parole non dite remise au cerveau ne part pas en V1), rien n'est compté comme les mots de la personne |

Journal (`core.brain.symphonia.announcement.*`, jamais le texte) : `received` (`announcement_id`, `kind`, `turn_id`,
`chars`, `unknown_kind`), `duplicate`, `rejected` (`count`), `held`, `relayed` ; puis la ligne de Core
`core.brain.notice_relayed` (ou `notice_dropped` avec sa raison, p. ex. `no_current_source` si aucun tour n'a encore
eu lieu depuis le démarrage de Core). Une réponse de poll perdue perd la parole, jamais la ligne de conversation
(Symphonia la garde). Tests : `test_symphonia_brain_backend.py` (`…announcement…` : relais unique, doublon, genre
inconnu, sans clé, attente du tour en vol, vrai Core qui publie une parole `result` qui réveille la voix, gardée tant
que la personne parle puis dite une fois, aucun tour envoyé), `test_symphonia_assistant_contract.py`. **Non vérifié
ici** : l'audio réel (poste sans micro ni haut-parleur).

**Depuis maestro-brains-v1 Slice 03 : deux sortes d'annonces.** Ce tableau décrit la **prose** du PA
(`delegated_mission_report`), devenue une voie de compatibilité : Symphonia ne la produit plus que si le rôle Speech
n'est pas lié ([legacy](legacy/prose-mission-report-announcements.md)). Quand Speech est lié, le long-poll remet des
**publications** (`speech_publication`), lues à part (`ActionsPoll.publications`) et jamais dites telles quelles :
`silent_context` → contexte discret (`brain.context.requested` → `thinking` en Duplex, message de contexte sans réponse
en `continuous_brain`), rendu aussitôt même pendant un tour ; `speak` → parole `result` que GPT-Live formule avec ses
mots (commentary encadré), après le tour en vol ; `verbatim` → texte exact ; `supersedes` et `expires_at` honorés. Ce
que Voice a réellement dit et entendu repart au Speech Brain (`POST …/observations`, ≤ 32 par envoi), jamais au PA.
Contrat client complet : [maestro-brains.md](maestro-brains.md) § Pont Voice / Speech.

## 7 ter. Un évènement réglé à l'écran interrompt Maestro — [construit] [éprouvé sur faux] (2026-12-12, Slice 13 agent-delegation-module-v1, partie B)

**Voulu (Humain, 2026-12-12, « c'est essentiel »)** : Maestro explique comment accepter une demande ou autoriser un
plugin ; la personne le fait à l'écran ; Maestro l'apprend **sans qu'on le lui dise**, s'arrête, dit « c'est bon, j'ai
bien reçu » et enchaîne. Côté Symphonia (partie A) : les écouteurs des boîtes Question et Approval annoncent à la
session Maestro vivante chaque règlement **fait à l'écran** (jamais celui fait par Maestro : pas d'écho), kind
`attention_settled`, `content` un **fait** pour le modèle vocal, et deux champs additifs (protocole 1 inchangé,
absents = la forme d'avant à l'octet) : `interrupt: true` et `source: {kind: "question"|"approval", id}`.

| Maillon | Où | Règle |
| --- | --- | --- |
| Lecture | `Announcement` (`interrupt`, `source` : `AnnouncementSource`, objet fermé) | absents tolérés ; `interrupt` non booléen ou `source` hors forme : l'annonce est écartée **seule** (`announcement.rejected`) ; fixture `tests/fixtures/symphonia_assistant/actions_poll_response_event.json`, aller-retour à l'octet |
| Jamais retenue | `SymphoniaConnection._receive_announcements` → file `_interrupts` ; `next_notices` la rend **avant tout** | jamais `announcement.held` par un tour en vol ; parole `result` de Core, `work_id` `event_interrupt:<announcement_id>`, échéance 30 s (`EVENT_INTERRUPT_TTL_S` : une prise d'acte trop tardive n'est plus dite) ; journal `announcement.received` / `relayed` avec `interrupt`, `source_kind`, `source_id`, jamais le texte |
| Core | `v2_app._announce_one_notice` → `BrainService.announce_notice` | inchangé : la parole emprunte l'intention courante, passe les portes de parole (Board inactif, tour écrit) |
| La bouche | `SpeechScheduler._event_interrupt` (`work_id` lu par `parse_event_interrupt_work_id`) | 1. **jamais pendant que la personne parle** : attendre qu'elle se taise (borné par l'échéance) ; 2. si Maestro parle, `interrupt_output("event_interrupt")` ; 3. lever le gel que CETTE coupure a posé (`voice.floor_released` raison `event_interrupt` : personne n'a pris la parole) ; 4. mettre la prise d'acte en file, dite dès que la sortie est libre. Une remise répétée ne coupe qu'une fois ; une coupure impossible est tracée (`voice.event_interrupt_failed`) et la prise d'acte part après la phrase |
| L'arrêt | `RealtimeConversationBridge.interrupt_for_event` → boîte de la tâche principale → `_barge_in(reason="event_interrupt")` | **la** séquence du barge-in, sans second chemin : gel de la bouche (`FLOOR_TAKEN`), verrou de lecture Live, arrêt du périphérique, `on_interruption` (`SpeechScheduler.note_interruption` : la phrase coupée est abandonnée, rien ne reprend de soi-même), annulation et troncature chez le fournisseur ; trace `voice.barge_in` avec `reason`. Rien à couper (Maestro se tait, ou réfléchit seulement : le tour du cerveau reste dû) : `voice.event_interrupt.nothing_to_cut` |
| La parole | `live_commentary` (`LIVE_EVENT_FRAME`) → `LiveFrontendSession.speak` (commentary de séance, jamais une délégation) | GPT-Live reçoit le fait encadré : « prends-en acte très brièvement avec tes mots, par exemple « C'est bon, j'ai bien reçu », puis enchaîne avec l'étape suivante » — aucune phrase enregistrée, aucun TTS figé. Le verrou de lecture posé par la coupure se lève à l'accusé de cet ajout |

- **Journal** : `voice.event_interrupt` (`phase` `received` | `queued` | `expired`, `cut`, `waited_for_user`,
  `user_speaking`), `voice.event_interrupt_failed`, `voice.event_interrupt.timeout`,
  `voice.event_interrupt.nothing_to_cut`, `voice.barge_in` `reason`.
- **Consentement local de Maestro** (contrôle de l'écran, Bare Hands) : aucun n'est réglé dans la fenêtre aujourd'hui
  (Bare Hands s'allume sans accord à cliquer ; `confirm` du routeur se dit à la voix). Le jour où il y en aura un, il
  prend le même chemin : une parole de Core `work_id` `event_interrupt_work_id(<réf. locale>)`
  (`jarvis/domain/speech_bridge.py`), rien d'autre à ajouter.
- **Limites** : sur Realtime (`continuous_brain`, sans GPT-Live), le fait serait dit tel quel (pas de cadre) ; un
  nouveau tour de la personne pendant l'attente peut périmer la prise d'acte (le PA lit de toute façon la boîte, sa
  vérité). **Non vérifié ici** : l'audio réel et un vrai GPT-Live (poste sans micro ni haut-parleur) ; la fixture de
  Symphonia n'existait pas encore au moment de l'écrire — celle de Jarvis a la forme du contrat de la Slice, à
  remplacer à l'octet quand elle existera.
- **Tests** : `tests/unit/test_event_interrupt.py` (fil, Core réel jusqu'à `brain.speech.requested`, cadre GPT-Live,
  séance Live, bridge, bouche), `tests/unit/test_symphonia_assistant_contract.py` (aller-retour de la fixture).

## 7 quater. Maestro pose à la voix les questions du grill — [construit] [éprouvé sur faux] (2026-12-12, Slice 15 agent-delegation-module-v1)

**Voulu (Humain, 2026-12-12)** : ce qui se passe dans le grill du Board est synchronisé avec Maestro. Maestro pose les
questions du grill à la voix ; la personne répond à Maestro ou en cliquant ; une réponse cliquée est sue de Maestro
(§ 7 ter) ; Maestro valide une question en relayant la réponse dite. Une seule question, celle de la boîte de Symphonia
(doctrine « une seule UI des questions ») : la voix ne crée aucune seconde UI.

Côté Symphonia (contrat `docs/concepts/maestro-interface.md` § 6.5.2) : quand une question du grill est déposée pour une
personne dont la session Maestro est vivante, le long-poll remet UNE annonce `kind: question_opened`, **sans**
`interrupt`, `source: {kind: "question", id}`, dont `content` est la question en **faits** pour le modèle vocal : qui
demande et la question, chaque choix par son libellé, la recommandation et sa raison, réponse libre ou non, le contexte
en dernier. Fixture copiée à l'octet : `tests/fixtures/symphonia_assistant/actions_poll_response_question_opened.json`.

| Maillon | Où | Règle |
| --- | --- | --- |
| Lecture | `Announcement` (genre connu `ANNOUNCEMENT_KIND_QUESTION_OPENED`) | même objet fermé que § 7 bis ; jamais `unknown_kind` |
| Attente normale | `SymphoniaConnection._receive_announcements` → file des annonces ; `next_notices` | comme toute annonce : retenue tant qu'un tour de la personne est en vol (`announcement.held`), puis rendue juste après ; **jamais** la file des interruptions |
| Parole | `SymphoniaPersonalAssistantBrainBackend._question_notice` | parole `result` de Core, `work_id` `question_opened:<announcement_id>`, **sans échéance** (la question reste ouverte jusqu'à sa réponse ; une réponse à l'écran arrive en `attention_settled`, § 7 ter, qui coupe Maestro) ; journal `announcement.relayed` avec `source_kind` / `source_id`, jamais le texte |
| La bouche | `SpeechScheduler` | rien de particulier : le `work_id` n'est pas celui d'une interruption, la parole attend la fin de la phrase en cours de Maestro et ne parle jamais par-dessus la personne |
| Réglée à l'écran avant d'être dite | `SymphoniaConnection._withdraw_question` ; `SpeechScheduler` (`SpeechRequest.supersedes`) | une `attention_settled` de `source {kind: "question", id}` retire de la file des annonces chaque `question_opened` de la même question pas encore confiée à Core (même poll, ou poll suivant pendant un tour en vol ; une `question_opened` servie après sa réponse dans le même poll n'y entre pas) : journal `announcement.withdrawn` (`announcement_id`, `source_id`, `settled_by`, `reason: settled_on_screen`), jamais le texte. Déjà confiée à Core, la question attend dans la file de la bouche : la question et la prise d'acte de sa réponse portent le même emplacement de parole (`supersedes_key` `question:<id>`, `question_slot_key`), la prise d'acte la remplace tant qu'elle n'a pas commencé (`voice.speech.superseded`, règle existante, comme l'accusé de calibration). Une question déjà dite n'est touchée nulle part |
| GPT-Live | `live_commentary` (`LIVE_QUESTION_FRAME`) → `LiveFrontendSession.speak` (commentary de séance, jamais une délégation) | les faits sont encadrés : « pose cette question à la personne quand tu as fini ta phrase, avec ses choix et la recommandation, avec tes mots et brièvement (ce n'est pas un texte à lire), puis attends sa réponse ; ne choisis jamais à sa place » |

- **La réponse dite** : la personne répond à Maestro ; sa phrase part au PA comme un tour ordinaire (rien de neuf côté
  Jarvis) ; le PA la relaie à la question avec `home.question.answer` (ses mots à elle, réglé « par Maestro » : jamais
  annoncé en retour) et le grill continue ; sa question suivante arrive par la même voie. Le PA ne relaie que la phrase
  qui NOMME le choix (« je prends la première option ») et redit le choix transmis ; un tour vocal de ≤ 3 mots ne règle
  jamais une question (Slice 12) ; il ne choisit jamais la recommandation à la place de la personne.
- **Limites** : sur Realtime (`continuous_brain`, sans GPT-Live), les faits seraient dits tels quels (pas de cadre), comme
  au § 7 ter. **Non vérifié ici** : l'audio réel et un vrai GPT-Live (poste sans micro ni haut-parleur).
- **Tests** : `tests/unit/test_grill_question_opened.py` (fil, attente du tour en vol puis parole `question_opened:`, aucun
  tour envoyé, cadre GPT-Live, séance Live, la bouche ne coupe pas ; réglée à l'écran dans le même poll, au poll
  suivant pendant un tour en vol, dans la file de la bouche ; déjà dite, ou une approbation : rien de retiré), `tests/unit/test_symphonia_assistant_contract.py`
  (aller-retour de la fixture).

## 8. Où l'état se lit

Un seul bloc, `AssistantConnectionStatus.to_payload()` (fixtures `assistant_status_local.json`,
`assistant_status_ready.json`, `assistant_status_degraded.json`), publié à trois endroits sans être recalculé :

| Surface | Champ | Propriétaire |
| --- | --- | --- |
| Core `GET /v1/health` | `assistant` | Slice 02 |
| Control Center `GET /api/status` (sondé chaque seconde par la page) | `assistant`, relu de Core dans le même battement que les autres lectures | Slice 05 |
| `launcher.json` (et `--state-file`) | `assistant` | Slice 05 |

En mode local le bloc vaut `{"mode": "local"}`. **[construit, Core]** `LocalProtocolServer(assistant_status=…)` reçoit
`backend.assistant_status` du composition root ; sans lui (mode local, tests), `/v1/health` porte toujours
`assistant: {"mode": "local"}`. Le bloc ne change pas `ready` : Core sert même dégradé. `assistant_status()` ne lève
jamais (un état incohérent, jamais attendu, est publié `degraded` `symphonia_error` et journalisé
`status_invalid`). La page montre `degraded` en **rouge persistant** avec `message` et la
prochaine tentative (`next_attempt_at`, `attempts`), et le nom du PA quand `ready` (Slice 05, interface existante
conservée).

Construit (Slice 05) ; **[éprouvé, Slice 06]** `ready` (nom du PA dans les bulles et la ligne « Agent » de la roue),
`degraded` (puce rouge à 1 440 et 390 px de large), `/api/status` et `--state-file` contre un vrai Displayer :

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

  Le nom du PA (`pa.display_name`) remplace « Maestro » là où la page nommait déjà l'assistant : bulles du Chat et
  ligne « Agent » du sous-menu Maestro de la roue (« Agent : Alfred · prêt », « inaccessible · mode dégradé ») ; sans
  nom de PA (avant le premier battement, mode local), la page dit « Maestro » (PM-D8). Les avis du mode assistant
  (message direct fermé, architecture vocale verrouillée) disent « votre assistant <nom du PA> », et sans nom
  « votre assistant Symphonia » (`JarvisAssistantStatus.phrase()`). Le code reste `jarvis` et le
  mot de réveil « Hey Jarvis ». Texte jamais tronqué (repli sur plusieurs lignes) : la ligne Agent de la roue porte
  `wrap` (attribut `data-tw-wrap`, propre à elle ; les autres lignes gardent leur ligne unique) et tient deux lignes de
  nom dans la rangée fixe de la roue (`layoutSubMenu`, rangées égales) — un nom de plus de deux lignes (au-delà d'environ
  36 caractères avec « Agent : ») déborderait sa rangée.

## 8 bis. Activité de la boule pour Symphonia Desktop — [construit] (tâche maestro-latency-navigation-home-app-store, Slice 05)

La boule de l'accueil de Symphonia (Desktop) montre **la même activité que la boule de la fenêtre** de Maestro. La
fenêtre (thème Cosmos, `control_center_work.js`) reçoit deux faits de `GET /api/status` (sondé chaque seconde) :
`voice_state` et `voice_online`, lus du bus visuel que Voice écrit (`VisualSignalBus` : `<racine runtime>/.voice_state`
et `.voice_heartbeat`, battement valable 5 s). Le Control Center les publie aussi, seuls, à une adresse légère :

`GET /api/maestro/activity` (`jarvis/runtime/maestro_activity.py`, `MaestroActivity` ; règle de lecture
`read_voice_signal`, la même fonction que `status()` appelle) :

```json
{"schema": "maestro.activity", "schema_version": 1, "epoch": "5f0c2b9e…", "seq": 42,
 "at": 1764403200000, "online": true, "state": "speaking"}
```

| Champ | Sens |
| --- | --- |
| `state` | `idle` \| `sleep` \| `waiting` \| `listening` \| `thinking` \| `speaking` — ce que la boule dessine (un contenu inconnu du fichier devient `idle`, comme `setSnapshot` le fait) ; `idle` quand Voice ne bat plus |
| `online` | Voice bat (même seuil que `/api/status`) ; `false` = la boule passe au gris (`OFF_COLOR`) |
| `epoch` | change à chaque démarrage du Control Center |
| `seq` | +1 chaque fois que la paire (`state`, `online`) lue diffère de la précédente, dans l'époque : un lecteur ordonne ses lectures par (`epoch`, `seq`) sans comparer d'horloges |
| `at` | instant de la lecture (ms Unix), informatif |

- **Aucun contenu** : ni transcription, ni texte, ni alerte, ni forme d'onde, ni audio, ni nom (épinglé par
  `tests/unit/test_maestro_activity.py`). **Lecture seule** : la route n'écrit rien (la remise à zéro d'un bus
  périmé reste à `/api/status`). Rien n'est journalisé par lecture.
- **Boucle locale seulement** : la route est dans `READ_GUARDED_ROUTES` (Host et `Origin` de boucle locale, au port
  du Control Center ; jamais `Sec-Fetch-Site: cross-site` ; `Origin: null` refusé). Desktop la lit depuis son main
  (`node:http`, sans `Origin`) à l'adresse `ui_url` du § 9.4.
- **Cadence** : le lecteur (Desktop) la sonde toutes les 200 ms **tant que l'accueil de Symphonia la montre**, et
  jamais sinon ; `launcher.json` (réécrit au plus toutes les 2 s) n'en est pas la source. Côté Symphonia :
  `docs/concepts/desktop-shell.md` § 15 (action et événement `maestro.activity` du Desktop Bridge).
- **La boule de la fenêtre lit la même route au même rythme** (« exactement la même activité que dans sa fenêtre ») :
  `control_center_work.js` (`orbActivity`, exposé `window.JarvisOrbActivity`) la sonde toutes les 200 ms **tant que le
  thème Cosmos est actif et la page visible** — une lecture à la fois, la suivante 200 ms après le début de la
  précédente, ordonnées par (`epoch`, `seq`), l'état appliqué une fois par changement. Une lecture de moins d'une
  seconde porte la boule ; `/api/status` (toujours sondé chaque seconde pour tout le reste) la reprend sinon. Page
  masquée, autre thème (le circuit imprimé n'en lit rien) : plus aucune lecture rapide ; de retour, elle reprend. Un
  échec ne casse rien (la boule reste juste par `/api/status`) : un avertissement console par série
  (`[cosmos] orb_activity_read_failed`), le retour aussi (`orb_activity_recovered`) ; une route absente (404) arrête la
  lecture rapide (`orb_activity_route_absent`). Mesuré contre un vrai Control Center : voir
  `tasks/maestro-latency-navigation-home-app-store/slices/05-maestro-activity-bridge/evidence/` côté Symphonia.
  Épinglé par `tests/unit/test_maestro_activity_window.py`.
- **Version** : un champ ajouté plus tard reste en version 1 (le lecteur ignore ce qu'il ne connaît pas) ; un champ
  qui change de sens fait une version 2. Un Jarvis d'avant cette route répond 404 : Desktop dit alors l'activité
  « inconnue », sans rien simuler.
- **Fixture partagée** `tests/fixtures/maestro_activity/orb_activity_v1.json`, **identique à l'octet** dans le dépôt
  Symphonia (même chemin) : le contrat, les exemples d'enveloppe, et le dessin que la boule de l'accueil reprend —
  couleurs (`STATE_COLORS`, `OFF_COLOR`, anneau de parole, étincelles de réflexion), cibles d'animation (`targets()`),
  lissage (`1 - exp(-dt·5.5)`, `dt` borné à [1 ms, 50 ms]), règle de mouvement réduit (rotation × 0,22), boule hors
  ligne à 45 %, mots des états (`control_center_jarvis_wheel.js`). Le test de chaque dépôt épingle la même empreinte
  SHA-256 ; celui de Jarvis vérifie chaque valeur contre le source Cosmos. Changer le dessin de la boule = changer la
  fixture des deux côtés.

## 8 ter. Sous-titres de Maestro — [construit] [éprouvé sur faux] (2026-12-11, branche `task/maestro-subtitles`)

**Décision Humain (2026-12-11)** : des sous-titres dans **la fenêtre de Maestro** (tous thèmes, pas sur l'accueil de
Symphonia), qui montrent **seulement la voix de Maestro** — jamais ce que la personne dit. Valable dans tous les modes
(local et assistant), toutes les compositions vocales qui passent par le bridge (Duplex GPT-Live, `continuous_brain`,
Realtime).

**Source du texte.** La transcription de sortie du fournisseur : `realtime.assistant_transcript_delta` (fragments) et,
quand le fournisseur en donne une, `realtime.assistant_transcript` (finale, qui remplace les fragments). Un réflexe
GPT-Live et une réponse du PA prononcée par la surface passent par le même chemin. La transcription de l'entrée
(`realtime.transcript_delta`, `realtime.transcript`) n'y entre jamais.

**Écriture (Voice, `jarvis/runtime/maestro_captions.py`, `MaestroCaptions`).**

- Le bridge (`RealtimeConversationBridge._dispatch`) copie chaque message de texte de sortie dans **sa file de
  lecture** : il n'est écrit (`_show_caption`) qu'une fois joué l'audio reçu avant lui — le texte suit la voix au lieu
  de la devancer (le fournisseur génère plus vite que le temps réel).
- Une sortie à la fois, identifiée comme le fait le bridge (`speech_id`, sinon `output_id`) : une nouvelle sortie
  remplace la précédente.
- **Barge-in** (`_barge_in`, au même point que `_drop_audio_before`) : le sous-titre est effacé, et la sortie coupée
  n'en écrit plus (le texte encore en file ou encore en vol est jeté, comme son audio). Fin de séance du bridge : effacé.
  `VisualSignalBus.reset()` (donc `offline()`) l'efface aussi.
- Fichier `<racine runtime>/.voice_caption` : `{"id", "text", "final", "ts"}`, réécrit au plus toutes les 100 ms
  (`WRITE_EVERY_S`, le dernier texte part toujours), fin du texte gardée sur 4 000 caractères.
- **Une panne de sous-titre n'arrête jamais la voix** : l'exception est tracée une fois par séance
  (`voice.caption_failed`, `code` `caption_write_failed` | `caption_clear_failed`) et la lecture continue.

**Lecture (Control Center).** `GET /api/maestro/caption` (`read_caption`), dans `READ_GUARDED_ROUTES` (boucle locale ;
le texte de Maestro ne sort pas de la machine par cette route) ; rien n'est journalisé par lecture :

```json
{"schema": "maestro.caption", "schema_version": 1, "online": true, "state": "speaking",
 "id": "speech-1", "text": "Bonjour, je regarde.", "final": false, "age_ms": 120}
```

`online` et `state` suivent la règle de `/api/maestro/activity` (`read_voice_signal`). Voice hors ligne, fichier
absent, abîmé ou plus vieux que 60 s (`MAX_AGE_S`) : `text` vide, `id` et `age_ms` nuls. La route
`/api/maestro/activity` reste **sans contenu** (§ 8 bis) : les sous-titres ont leur propre route.

**Affichage (fenêtre, `control_center_work.js`, `maestroCaptions`).**

- Une bande centrée en bas de la fenêtre, au-dessus du visualiseur, sans capter la souris (`pointer-events: none`),
  `role="status"`, `aria-live="off"` (Maestro le dit déjà à voix haute).
- **Seule la phrase en cours**, entière ; une phrase de plus de 130 caractères passe par tranches de mots, comme un
  sous-titre de film — jamais de « … » ni de coupe au milieu d'un mot.
- Visible pendant que la boule est `speaking`, puis 2,5 s après la fin de la parole ou le dernier mot ; une fois
  effacé, le même sous-titre ne revient pas au début de la parole suivante. Effacé par Voice (barge-in) : disparaît
  tout de suite. Un vieux sous-titre trouvé au chargement de la page ne s'affiche pas (`age_ms`).
- Lecture toutes les 200 ms pendant la parole ou tant qu'un sous-titre est affiché, toutes les 600 ms sinon, jamais
  page masquée, une à la fois. Enveloppe étrangère ignorée ; un échec dit une fois sur la console, son retour aussi ;
  une route absente (404, Control Center plus ancien) arrête la lecture jusqu'au rechargement.

**Tests.** `tests/unit/test_maestro_captions.py` (écrivain, lecture, route, bridge : texte au rythme de l'audio joué,
barge-in, parole de l'utilisateur exclue, panne sans effet sur la voix) ; `tests/unit/test_maestro_captions_window.py`
(le vrai code de la fenêtre exécuté dans node). **Reste à éprouver** sur le poste Windows de l'Humain avec GPT-Live
réel : rythme perçu du texte par rapport à la voix.

## 9. Lancement, focus, amorçage — Desktop

Contrat demandé par la tâche sœur `symphonia-desktop-shell-pa-v1` : Desktop lance Jarvis, ne le reconstruit pas.
Point d'entrée : **`launch`** (`jarvis/runtime/product_launcher.py`), le seul qui possède déjà l'instance unique
(`InstanceLock`, `<racine runtime>/launcher.lock`), l'état publié (`launcher.json`) et la réouverture
(`reopen_running`). **Construit (Slice 05)** ; preuve : `tests/unit/test_product_launcher_assistant.py`. **[éprouvé,
Slice 06]** depuis le checkout de développement (Linux) : premier lancement `running` + `ready` en 16 s ; second
lancement, même mode et même origine, sortie **0** en 0,5 s (lien déposé, page non rouverte : `JARVIS_OPEN_BROWSER=0`) ;
« Quitter Maestro » (`POST /api/product/quit`) sortie **0**, `launcher.json`, `--state-file`, jeton de Core et boîte de
dépôt effacés, Maestro Session fermée côté serveur ; mode local depuis un checkout : sortie **1** `not_installed_product`
(inchangé).

### 9.1 Commande (une par système)

| Cas | Commande |
| --- | --- |
| Windows, produit installé | `<install>\runtime\python\python.exe -B -m jarvis launch --mode symphonia-assistant --symphonia-url <origine> [--state-file <chemin>]`, lancé avec `CREATE_NO_WINDOW` et stderr capturé (pas `pythonw.exe`, qui n'a pas de stderr) |
| macOS, produit installé | `<JARVIS.app>/Contents/Resources/package/runtime/python/bin/python3 -B -m jarvis launch …` (mêmes arguments ; `docs/macos-portability.md`) |
| Checkout de développement | `<checkout>/.venv/Scripts/python.exe` (Windows) ou `<checkout>/.venv/bin/python` `-m jarvis launch …`, **dossier courant = le checkout** (sa racine runtime de développement est `./runtime`, sauf `JARVIS_RUNTIME_DIR`), URL locale admise (`http://127.0.0.1:8000`) |

**Racine runtime de l'instance** (où vivent `launcher.json`, le verrou, la boîte du lien et `logs/` ;
`V2Settings.runtime_root` → `jarvis/data_root.py` `resolve_runtime_root` / `default_runtime_root`) :
`JARVIS_RUNTIME_DIR` s'il est posé (relatif : au dossier courant) ; sinon, produit installé, la maison du produit
(`jarvis/installation.py` `ProductHome.runtime`) — Windows `%LOCALAPPDATA%\CIRCOE\Jarvis\runtime\launcher.json`,
macOS (plan, non construit) `~/Library/Application Support/CIRCOE/Jarvis/runtime/launcher.json` ; sinon, checkout de
développement, `<dossier courant>/runtime/launcher.json` (le dossier courant est le checkout). Ces dossiers
`CIRCOE\Jarvis` sont des chemins : ils ne changent pas (règle du nom, PM-D8).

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
   page (`reopen_running`) et sortir **0**. Le lien déposé à l'étape 3 attend dans la boîte : le Core en cours ne la lit
   que lorsqu'il n'a plus de cookie valable (session expirée, refusée) — il ne remplace pas une session qui marche. Un
   lien vit 10 minutes ; la boîte est effacée à l'arrêt de l'instance. Autre mode ou autre origine → sortie **4**
   `already_running_other_mode` ;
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
| 0 | instance déjà ouverte dans le même mode (page rouverte) ; ou arrêt propre après « Quitter Maestro » |
| 1 | échec du lancement (enfant impossible, Core pas prêt dans le délai…) |
| 2 | configuration refusée (mode, URL, admission) |
| 3 | `ports_in_use` |
| 4 | `already_running_other_mode` |
| 130 | Ctrl+C |

En cas d'échec, la **dernière ligne de stderr** est exactement `jarvis-launch: <code>: <message>` (une ligne, sans
identifiant ni chemin d'identifiant), `<code>` étant le code stable (`symphonia_url_missing`, `ports_in_use`,
`child_unstartable`…).

### 9.4 Fichier d'état

`<racine runtime>/launcher.json` (racine : § 9.1, « Racine runtime de l'instance »), recopié à l'identique dans
`--state-file` quand il est donné, écrit atomiquement, effacé à l'arrêt. **Seul le lanceur qui tient l'instance
écrit** : une invocation de focus (§ 9.2 point 4 : verrou déjà tenu, sortie 0) ne crée ni ne rafraîchit le
`--state-file` qu'elle reçoit — une copie à part deviendrait périmée (elle garderait par exemple sa dernière `phase`
après « Quitter Maestro »). Après un focus, Desktop surveille donc le `launcher.json` VIVANT de la racine runtime. `schema: "jarvis.launcher-state"`, **`schema_version: 2`** ajoute à la version 1 :

| Champ | Valeurs |
| --- | --- |
| `phase` | `starting` (avant Core et Control Center prêts) \| `running` \| `stopping` |
| `assistant` | le bloc du § 8, relu de Core `/v1/health` par la boucle de veille (au plus toutes les 2 s) ; `{"mode": "local"}` d'emblée en mode local ; `null` en mode assistant tant que Core n'a pas répondu ; un corps illisible garde le dernier bloc publié |
| `assistant_mode` | **ajout de la construction** : `{"mode": "local" \| "symphonia", "symphonia_origin": <origine> \| null}`, le mode **configuré** du lanceur (ce que ses enfants ont reçu) ; lu par une seconde invocation (§ 9.2 point 4) même avant que Core ait publié son bloc |

`ui_url` (`http://127.0.0.1:<port de l'interface>/`, déjà en version 1) est l'adresse du Control Center : Desktop la
charge dans sa propre fenêtre (Electron) et n'ouvre jamais de navigateur (`JARVIS_OPEN_BROWSER=0`, PM-D8).

`launcher.json` est publié dès `phase: starting` (avant Core). Un `--state-file` dont la **première** écriture échoue
arrête le lancement (**1** `state_file_unwritable` : Desktop n'aurait aucun moyen de savoir que Jarvis tourne) ; une
écriture suivante qui échoue est journalisée.

Desktop sait que Jarvis est utilisable quand `phase = running` et `assistant.connection = ready` ; un fichier absent
après la sortie du processus = échec, expliqué par le code de sortie et la ligne stderr.

### 9.5 Maestro s'ouvre actif : Voix active, accueil du PA, réveil à la réouverture — [construit] [éprouvé en bac à sable] (tâche maestro-hands-welcome-open-pages, Slice 03, contrat C6)

Décisions Humain D2 (l'accueil est **généré par le PA**, jamais un texte figé) et D3 (à l'ouverture, Maestro est actif
tout de suite, sans mot d'éveil). Le tour envoyé au PA : § 5.9.

**Le lancement a un identifiant.** Le lanceur tire un `launch_id` (`jvl_` + 16 hexadécimaux, `new_launch_id`) par
lancement et le passe à chacun de ses enfants (`JARVIS_LAUNCH_ID`, journal `launcher.start` → `launch_id`). Core le
lit au démarrage (`core.assistant.launch`, `launch_id_source: env`) ; sans lui (processus lancés à la main), Core en
tire un pour son processus (`process`) ; illisible : `core.assistant.launch_id_invalid` (`warning`) puis `process`.
Une invocation de focus (§ 9.2 point 4) ne démarre aucun enfant : son identifiant ne sert à rien.

**La Voix s'ouvre d'elle-même** (`jarvis/runtime/assistant_opening.py`, `open_on_launch`, tâche
`jarvis-voice-launch-opening` de `_run_voice_v2`, en mode assistant seulement ; jamais pour une pile qui en remplace
une autre — `switch_handoff`, `voice.launch_opening.skipped` `voice_switch`) :

1. attendre `assistant.connection == "ready"` sur `/v1/health` (sondé chaque seconde, au plus **90 s**) ; au-delà,
   `not_ready` : rien n'est ouvert ni demandé (la page s'en charge, écrit seulement) ;
2. `GET /v1/assistant/welcome` : une Voix de ce lancement s'est **déjà ouverte** (`voice_opened: true` : cette Voix
   est une Voix relancée) → `skipped` `already_opened`, elle reste au repos. **Un accueil déjà envoyé par la page ne
   retient jamais la première Voix** (revue de la Slice 03, D3) : sur un premier lancement lent, la page peut voir la
   Voix `not_running` / `degraded` au moment de `ready` et envoyer l'accueil avant elle ; la Voix s'ouvre quand même ;
3. ouvrir la séance par le déclencheur **`launch`** : `PersistentVoiceRuntime.open_unattended` met la demande en file
   (`request_open`) et c'est la boucle `run()`, seule propriétaire de la séance, qui l'ouvre (`voice.unattended_open`) ;
   au plus **60 s** (`launch_opening_open_timeout`). Un geste de la personne arrivé au même instant passe devant.
   Pas d'accueil figé (`voice_greeting.py` ne parle qu'au déclencheur `wake`), et plus du tout dans ce processus
   (`_greeted` posé : le PA a déjà accueilli) ;
4. attendre que l'ordonnanceur de parole soit abonné à `/v1/events` (`SpeechScheduler.wait_subscribed`, au plus
   **10 s**) : Core ne rejoue rien, une parole publiée avant serait perdue ;
5. `POST /v1/assistant/welcome` `{"requested_by": "voice", "voice_opened": <la séance s'est ouverte>}`. Demandé
   **même si la séance n'a pas pu s'ouvrir** (fournisseur injoignable, clé absente) : l'accueil est alors écrit au
   Chat, pas dit (`welcome_requested` → `spoken: false`), et la Voix ne se dit pas ouverte (une Voix relancée pourra
   encore s'ouvrir). Déjà envoyé par la page : `already_submitted` (issue `welcome_already_sent`), **aucun second
   accueil** ; la Voix reste ouverte. Sa parole, publiée avant que ce processus Voice écoute, n'est pas redite (Core ne
   rejoue rien) — mais une Voix déjà au repos et abonnée quand la page l'envoie s'ouvre pour la dire, une fois (fin de
   tâche reçue au repos, déclencheur `completion`).

**La garde est dans Core** (`jarvis/core/assistant_welcome.py`, `AssistantWelcome`) : **au plus un accueil par
processus Core et par `launch_id`**, demandes sérialisées (Voix et page en même temps : une seule soumission). Elle
n'est **pas** consommée par un refus (connexion pas prête, Core qui s'arrête) : l'appelant redemande. Second fait,
distinct : **une Voix de ce lancement s'est ouverte** (`voice_opened`, dit par la Voix, retenu même si l'accueil est
refusé ou déjà parti, journal `core.assistant.welcome.voice_opened`) — c'est lui seul qui retient une Voix relancée au
repos, jamais `requested_by`. Core soumet un tour
`source = system`, corrélation `greeting:<launch_id>`, sur la conversation de la liaison courante (celle du Chat et de
la Voix) ; son texte persisté (`WELCOME_TURN_TEXT`) n'est jamais transmis ni montré. Un Core redémarré dans le même
lancement retrouve le tour durable de cette corrélation (doublon : aucun second envoi ;
`test_a_core_restarted_in_the_same_launch_does_not_welcome_twice`). Symphonia tient sa propre garde
(un accueil par Maestro Session, rejeu par `client_request_id`).

| Route | Appelée par | Réponse |
| --- | --- | --- |
| Core `GET /v1/assistant/welcome` | la Voix | `{schema_version: 1, launch_id, launch_id_source, status: "pending" \| "submitted", correlation_id, conversation_id, turn_id, submitted_at, requested_by, voice_opened, voice_opened_at}` |
| Core `POST /v1/assistant/welcome` `{"requested_by": "voice" \| "page", "voice_opened"?: bool}` (corps fermé ; `voice_opened` de la Voix seulement) | la Voix ; le relais du Control Center | 202 `outcome: "submitted"` ; 200 `"already_submitted"` ; 409 `assistant_welcome_not_ready` (+ `connection`) ; 409 `assistant_welcome_local_mode` (mode local, aussi sur `GET`) ; 503 `core_stopping` ; 400 corps |
| Control Center `GET` / `POST /api/assistant/welcome` | la page | relais (`chat_relay.py`) ; `requested_by` toujours forcé à `page`, le corps du navigateur n'est pas relayé |
| Core `POST /v1/voice/channel/wake` `{"client_request_id": "<uuid>"}` | le relais du Control Center | 202 `{request_id: "vcw-…", state, status: "pending"}` (idempotent par clé ; une demande vivante à la fois) ; 200 rien à faire (`active`, `connecting`, `absent` : aucun Voice) ; 409 `voice_switching` (« Passer au chat » en cours) |
| Control Center `POST /api/voice/wake` | Desktop, depuis son main (§ 9.4 `ui_url`) | corps vide (sans `Content-Type`) ou `{"client_request_id"}` en JSON ; relais tel quel |

Les deux routes du Control Center sont gardées comme `/api/chat` (dans `READ_GUARDED_ROUTES` par `GUARDED_PREFIXES` de
`chat_relay.py`) : Host de bouclage, `Origin` de bouclage s'il existe — un appel **sans `Origin`** est accepté, comme
`/api/barehands/commands` —, jamais `Sec-Fetch-Site: cross-site`, jamais une écriture `same-site`.

**Voix coupée ou indisponible : la page demande l'accueil** (`control_center_assistant.js`,
`window.JarvisAssistantWelcome`, appelé à chaque battement de `/api/status` par `renderAssistant`). Au premier `ready`
vu, elle lit `GET /api/voice/lifecycle` : `off`, `stopping`, `degraded` ou `not_running` → demande tout de suite ;
sinon (une Voix tourne et le fera) → demande après une grâce de **45 s** (Core répond alors `already_submitted`).
Une demande par chargement de page ; un refus (`assistant_welcome_not_ready`, Core injoignable) est redemandé au plus
deux fois, à 10 s. Aucune action de la personne : pas de toast, une ligne console par issue
(`[assistant] welcome_requested` / `welcome_request_refused`). L'accueil est écrit ; il n'est dit que si une séance
vocale écoute à ce moment.

**Réouverture : la Voix se réveille, sans nouvel accueil.** Quand la personne clique Maestro alors qu'il tourne déjà
(Desktop, Slice 06 : fenêtre recréée ou ramenée), Desktop appelle `POST /api/voice/wake`. Core garde la demande
(`WakeRequest`, `jarvis/domain/voice_channel.py`) et la rend à Voice dans la réponse de son rapport d'une seconde
(`wake_request: {request_id, requested_at}`, à côté de `disable_request`, même canal Core → Voix). Voice la confie une
fois à sa boucle (`request_open("reopen")`, sans attendre le fournisseur dans le tic de supervision) : déclencheur
`reopen`, aucun accueil. Core conclut la demande dès qu'un rapport dit `connecting` ou `active` ; sinon elle expire en
**10 s** (`voice_wake_expired`, journalisé). Un Voice d'avant cette Slice ignore le champ : la demande expire et le
dit.

**Mise en veille (cartes du 7 décembre 2026)** : un seul minuteur, le réglage « Mise en veille après inactivité »
(`active_timeout_s`), **5 minutes par défaut** en mode assistant (`assistant_containment.maestro_sleep_timeout` ; un 90
enregistré est le défaut local recopié par le Control Center, lu comme 300 s). Il ferme la séance et borne la fenêtre
où la personne n'a pas à redire « Maestro » ; il court depuis le dernier mot (de la personne ou de Maestro), est
suspendu pendant que Maestro parle et repart à la fin de sa parole ; la veille se voit (boule grise `sleep`, jamais le
bleu de l'écoute). La voix de la personne coupe Maestro, y compris quand seule sa phrase transcrite le prouve. Détail :
[voice-lifecycle.md](voice-lifecycle.md) § *Maestro: one sleep timer from the last word* et § *Cutting Maestro off*.
**Inchangé** : le Chat verrouillé pendant que la Voix est active (« Passer au chat »).

**Preuve** : `tests/unit/test_assistant_opening.py` — la chaîne entière en mémoire (faux Symphonia → vrai backend →
vrai Core avec sa garde → vrai client → vrai `PersistentVoiceRuntime` `continuous_brain` et son ordonnanceur, seuls la
session fournisseur, l'audio et le mot d'éveil étant les doubles du profil `virtual`) : Voix `active` sans touche, une
seule parole demandée à la surface (la réponse du PA, jamais l'accueil figé), une bulle du PA et aucune bulle de la
personne au Chat, pas de second accueil (Voix relancée : reste au repos ; page : `already_submitted`) ; la course de
la revue — page d'abord, Voix ensuite : la Voix s'ouvre sans touche, aucun second accueil, puis une Voix relancée reste
au repos ; réveil par `/v1/voice/channel/wake` sans accueil ; issues dégradées. `test_assistant_welcome.py`
(garde, route, `launch_id`), `test_voice_channel_service.py` / `test_voice_channel_protocol.py` (réveil : service,
Desktop sans `Origin` ni corps, garde), `test_voice_channel_reporter.py` (réveil côté Voix, boucle `run()`),
`test_assistant_status_js.py` (décisions de la page). **Non vérifié ici** : l'audio réel (poste sans micro ni
haut-parleur) — contrôle Humain HV-1 sur Windows.

**[éprouvé en bac à sable, 2026-11-30, Linux]** `python -m jarvis launch --mode symphonia-assistant` (ports et racines
propres, `JARVIS_LAUNCH_VOICE=0`) contre le faux Symphonia lancé comme processus (accueil scripté, 1,5 s), la Voix
étant le runtime de `_run_voice_v2` (`PersistentVoiceRuntime`, `open_on_launch`, `_voice_timeout_loop`, bus visuel et
journal réels) avec les doubles du profil `virtual` pour la session fournisseur, l'audio et le mot d'éveil (ni clé
fournisseur ni périphérique audio sur ce poste). Lancement 1 : connexion `ready`, Voix `active` sans touche 1,0 s
après le début de l'attente (`voice.unattended_open` `launch`), accueil `kind: "greeting"` `jarvis:greeting:jvl_…`
envoyé une fois, réponse du PA demandée à la surface vocale 2 s plus tard (`speak` de la session), deux
`brain.message.published` de la corrélation `greeting:<launch_id>` repliés en une bulle « Alfred » au Chat, aucun
`user.transcript.accepted`. Voix endormie puis `curl -X POST /api/voice/wake` (sans `Origin` ni corps) : 202, la Voix se
rouvre en moins d'une seconde (`reopen`), rien n'est dit, aucun second accueil ; le même appel avec
`Sec-Fetch-Site: cross-site` ou un `Origin` étranger : 403. Lancement 2 (Voix non lancée, `degraded`
`voice_not_launched`) : la page du Control Center ouverte dans Chrome sans tête demande l'accueil d'elle-même
(`[assistant] welcome_requested` `voice_degraded`, 202) et la bulle s'affiche au Chat ; une invocation de focus sort en
0 sans nouvel accueil (un accueil par lancement).

## 10. Capacités locales (Slice 04, vue client) — [construit] [éprouvé]

Le PA peut demander à Jarvis d'exécuter une capacité locale (`maestro.<nom>`, fil Symphonia § 8). Code :
`jarvis/adapters/symphonia_capabilities.py` (liste blanche, exécuteur) et `SymphoniaConnection`
(`jarvis/adapters/symphonia_brain.py` : manifeste, tâches, échéances, envoi du résultat).

- **Manifeste = liste blanche explicite** (`ALLOWLIST`, plus `barehands` ci-dessous), annoncé à l'enregistrement. V1 : **une** entrée de lecture,
  `memory_search` (`side_effect: read`, délai 20 s) — la mémoire à long terme de Jarvis cherchée par l'outil mémoire
  DU CERVEAU (`BrainMemoryTools.search` : portées de la politique du cerveau, au plus 3 appels mémoire par tour du PA,
  un tour neuf du PA — un `turn_id` neuf — rouvre le budget). Schéma fermé (`query` 1-2 000 caractères, `limit` 1-8),
  sortie `{items: [{id, title, text, level, retention, source, revision, why}], degraded, calls_left}` (la forme de
  `GET /v1/memory/brain/search`, `SearchOutcome.to_payload`). Annoncée seulement quand Core a une mémoire
  (`CoreToolRouter.memory_available`) ; sans exécuteur branché, le manifeste est vide.
- **Hors liste en V1** : `calendar_list` / `calendar_get` / `drive_search` / `drive_get` / `drive_read` (pourtant
  `READ_ONLY`). Sans identifiants Google, l'agenda de Core est un agenda de repli en mémoire (un succès vide mentirait)
  et Drive répond « Aucun Google Drive n'est configuré » ; Symphonia a ses propres outils d'agenda. Les ajouter = une
  entrée de `ALLOWLIST` + un test, le jour où leurs identifiants sont prouvés. Rien de générique : un nom hors liste
  n'atteint jamais le routeur (`unavailable` `maestro_capability_unknown`) ; ni shell, ni fichier, ni DOM.
- **Exécution par le chemin de Jarvis** (PM-D4 amendée) : `CoreToolRouter.call` — le routeur EN PROCESSUS de Core, celui
  de `POST /v1/tools/call` — et sa politique `V2ActionBroker`. Constat de lecture : le routeur avait `memory_search`
  dans sa table de politique (`READ_ONLY`) mais aucune exécution (il répondait `deny`) ; la Slice 04 l'a branchée sur
  `BrainMemoryTools` (`jarvis/core/v2_tools.py`, `memory_tools=lambda: self.memory.tools`). Core remet le routeur au
  backend par la capacité optionnelle `attach_core_tools` (§ 7), sondée après `attach_diagnostics`.
- **La politique locale décide, jamais Symphonia** : `confirm` n'est **jamais** accordé à distance (la confirmation que
  le routeur garde en attente est retirée par un « non », puis `denied` `jarvis_confirmation_required`) ; `clarify` →
  `denied` `jarvis_policy_clarify` ; `deny` → `denied` `jarvis_policy_denied` (ou `unavailable` `memory_unavailable`
  quand Core n'a pas de mémoire) ; budget mémoire épuisé → `denied` `memory_tool_budget_exceeded` ; portée refusée →
  `denied` `memory_scope_denied` ; arguments hors contrat, requête sans mot cherchable → `error` `invalid_arguments` ;
  défaut de Jarvis → `error` `local_capability_failed` (type journalisé, jamais le message brut).
- **Cycle de vie** : chaque action remise par le long-poll s'exécute dans **sa propre tâche** ; le long-poll continue et
  tient le bail. Jamais commencée après son `deadline` (`action.expired`) ; bornée par l'échéance moins
  `ACTION_RESULT_MARGIN_S` (1 s), au-delà `timeout` `local_deadline` (la durée annoncée par le serveur,
  `deadline - issued_at`, borne aussi, contre un décalage d'horloge). Un résultat refusé par le serveur
  (`already_settled`, session perdue) est journalisé et oublié, jamais renvoyé. **Déconnexion** (long-poll en échec,
  identifiants perdus, arrêt de Core, manifeste changé) : le travail local en vol est **annulé**, rien n'est soldé ni
  rejoué. **Manifeste changé** sur une session vivante : ré-enregistrement (remplacement, même `instance_id`) ; le
  serveur solde `unavailable` ce que l'ancienne session avait en attente.
- **Exception étroite : `barehands`** (contrat C3 de maestro-hands-welcome-open-pages, décision Humain D4) —
  **[construit]**. La seule capacité hors lecture, classe `side_effect: local_control` (réversible, sans donnée de la
  personne, n'agit que sur cet ordinateur ; Symphonia ne l'accepte que pour sa table fermée `{"barehands"}`).
  Descripteur = la fixture partagée `tests/fixtures/symphonia_assistant/capability_barehands.json` (`BAREHANDS` de
  `symphonia_capabilities.py`, testé à l'octet) : `{"action": "activate" | "sleep"}`, sortie
  `{"lifecycle", "target"}`, délai 10 s ; à n'appeler que sur demande explicite de la personne. **Annoncée seulement**
  quand le pilote est branché (mode assistant : `jarvis/app.py` le construit) **et** que les modèles MediaPipe requis
  sont installés (`barehands_test_mode.describe_assets` sur le dossier du Control Center). Elle ne passe pas par
  `CoreToolRouter` : le pilote `ControlCenterBarehands` (`jarvis/adapters/barehands_capability.py`) va de Core au
  Control Center **en boucle locale**, par les routes de la voix et du serveur MCP `jarvis-barehands` :
  `GET /api/barehands` (modèles, interrupteur maître) ; interrupteur éteint → `POST /api/barehands {"enabled": true}` ;
  puis `POST /api/barehands/commands {"command": "activate" | "deactivate"}` (`sleep` du PA = `deactivate` : veille,
  caméra gardée). Une commande prise sans reçu dans les 3 s du canal (`barehands_command_expired` : la caméra démarre)
  est redemandée **une** fois — les deux commandes sont idempotentes. Le reçu de la page dit l'état atteint et où la
  main agit (`target` : `symphonia` quand Symphonia Desktop lit le flux de la main, sinon `control_center` ;
  `docs/barehands-contracts.md` § 18). Issues : `ok` `{lifecycle, target}` (`target` `null` si la page ne l'a pas
  dit) ; `unavailable` `barehands_assets_missing` (modèles absents) ; `unavailable` `barehands_no_visible_page`
  (fenêtre de Maestro fermée ou cachée) ; `unavailable` `barehands_channel_unreachable` (le Control Center ne répond
  pas) ; `error` avec le code de la page ou du canal, tel quel (`barehands_lifecycle_refused` + sa raison,
  `barehands_command_expired`, `barehands_command_busy`…) ; `error` `invalid_arguments` (arguments hors schéma,
  jamais transmis) ; `error` `local_capability_failed` (réponse illisible, défaut de Jarvis). La politique locale
  décide ; Symphonia ne confirme rien à distance. **Jamais un clic** : le flux de la main n'a qu'un écrivain, la page
  du Control Center (H5). Journal : `core.brain.symphonia.action.barehands` (action, commande, `switched_on`, issue,
  cycle de vie, cible, code ; `warning` sur un refus, `error` sur un défaut) et `action.barehands_retry`.
  Tests : `tests/unit/test_barehands_capability.py` (descripteur, annonce, issues, et de bout en bout sur le vrai
  Control Center avec une page simulée). **[éprouvé]** 2026-11-30 sur un vrai Control Center (port 18884, mode
  assistant) et une page headless (Chrome, fausse caméra, faux MediaPipe à main scriptée), un lecteur SSE branché :
  `activate` → `ok {"lifecycle": "active", "target": "symphonia"}` (interrupteur allumé au passage), `sleep` →
  `ok {"lifecycle": "sleep", "target": "symphonia"}`. Côté page (Slice 04b) : la même condition (mode assistant,
  modèles du même dossier) fait de Bare Hands un geste du produit même en édition `presentation` — cycle de vie
  dans la roue, « La main pilote », section ordinaire des Réglages ; sans modèles, la roue dit pourquoi
  (`docs/barehands-contracts.md` § 1 › *Bare Hands dans l'édition produit*).
- **[éprouvé]** 2026-11-27 contre un vrai Displayer (port 18781) et un vrai Core en mode assistant (port 18782),
  mémoire semée par l'API de Jarvis (`POST /v1/memory/candidates` puis décision `accept`) : enregistrement
  `capabilities: ["memory_search"]`, action reçue puis soldée `ok` en 5 ms, le PA (modèle scripté côté serveur,
  outil de dev non versionné) a lu la vraie note et Jarvis a dit sa réponse. Jarvis tué (SIGKILL) : l'action suivante
  est remise dans le long-poll mort puis soldée `timeout` par le serveur, la suivante `timeout`, la dernière
  `unavailable` (`maestro_session_expired`) à l'expiration du bail, et l'outil `maestro.memory_search` disparaît de
  l'étape suivante du PA. Détail : contrat Symphonia § 8.6.

- **Capacités d'interface de l'UI Brain** (tâche maestro-brains-v1, Slice 05) — **[construit]**. Quand Core a branché
  sa scène (`attach_ui_scene`, sondée après `attach_core_tools`), le manifeste ajoute les sept capacités `ui_*`
  (classes `read` / `ui_presentation`), exécutées par `jarvis/runtime/maestro_ui_capabilities.py` sur les pièces du Tool
  Brain ; seul le run de l'agent lié au rôle UI de Symphonia les reçoit. La connexion relit aussi les rôles
  (`GET /api/maestro/brains`) et publie l'état du rôle UI : lié, l'écran n'a qu'un propriétaire. Détail :
  `docs/maestro-brains.md` § UI Brain ; correspondance : `docs/tool-brain-contracts.md` § 20.

## 11. Journal

`RuntimeJournal` de Core, événements `core.brain.symphonia.*` : changement d'état (`connection`, `reason`, `attempts`),
enregistrement / renouvellement après interruption / remplacement / fermeture de session (identifiants seulement),
tour transmis / terminé / échoué (`correlation_id`, `turn_id`, code), tours non transmis (incertain, pièces jointes).
Le chemin normal est journalisé en `info`. Jamais un jeton, un cookie, un lien, le texte d'un tour ni `details`.

**[construit]** Genres émis (préfixe `core.brain.symphonia.`) : `connection` (chaque transition ; `error` en `degraded`,
`warning` en `reconnecting`), `login_link_redeemed` (`source` : `env` / `file` / `inbox`), `login_link_refused`,
`login_link_unreadable`, `login_link_unconsumed`, `cookie_expired`, `credentials_dropped`, `session_registered`
(`replaced_session_id`, `maestro_module`, `refused_capabilities`), `session_lost`, `session_closed`,
`session_close_failed`, `call_failed` (`operation`, `code`, `status`, `reaction`, `reason`, `attempts`,
`exception_type`), `supervisor_failed`, `turn_dispatched` (`turn_id`, `replayed`, `session_id`), `dispatch_retry`, `turn_completed`
(`answer_chars`), `turn_failed_remote` (`code` du serveur et son message, borné), `turn_failed` (`error_class`,
`code`), `turn_cancelled`, `turn_stop_requested` (`outcome`), `turn_stop_failed`, `uncertain_dropped` (`code` :
`address_uncertain`),
`attachments_dropped`, `system_turn_dropped`, `status_invalid`, `pa_changed` (Slice 06 : `previous_agent_id`,
`agent_id`), et pour l'accueil de lancement (§ 5.9) `greeting_dispatched` (`launch_id`, `turn_id`, `replayed`),
`greeting_completed` (`answer_chars`), `greeting_failed` (`error_class`, `code` ; `info` pour
`maestro_greeting_already_sent`, sinon `warning`). Le composition root écrit aussi `brain.backend` « Cerveau relié à
l'Assistant personnel de Symphonia » (`url` : l'origine) ; le serveur de Core écrit
`core.back_brain.assistant_mode_refused` (`warning`, code, `conversation_id`) quand il refuse une tâche Back Brain
(§ 3).

**[construit, décision Humain D8] Phrase mise de côté** (§ 5.6 ; identifiants et code, jamais les mots) : backend
`core.brain.symphonia.uncertain_dropped` (`info`, `conversation_id`, `correlation_id`, `code: address_uncertain`) ;
Core `core.brain.turn_set_aside` (`info`, mêmes identifiants, `code`, `conversation_event_id` : joint l'événement
`brain.turn.set_aside`), ou `core.brain.backend_contract_violation` (`error`, `code: set_aside_not_uncertain`) si un
backend met de côté un tour qui n'était pas incertain ; page : console `[chat] chat.set_aside_shown`
(`event_id`, `correlation_id`), une ligne par phrase montrée.

**[construit, tâche maestro-hands-welcome-open-pages, Slice 03] Maestro s'ouvre actif** (§ 9.5 ; identifiants et
codes seulement, jamais un texte) :

| Où | Genres |
| --- | --- |
| Lanceur | `launcher.start` porte `launch_id` |
| Core (`trace.jsonl`) | `core.assistant.launch` (`launch_id`, `launch_id_source`), `core.assistant.launch_id_invalid` (`warning`) ; `core.assistant.welcome.submitted` (`launch_id`, `requested_by`, `conversation_id`, `correlation_id`, `turn_id`), `.already_submitted` (`requested_by`, `first_requested_by`), `.refused` (`code`, `connection`), `.voice_opened` (`welcome_already_submitted`) ; `core.voice_channel.wake_requested`, `.wake_settled` (`status`, `code` : `voice_wake_expired`), `.wake_not_needed` (`voice_state`), `.wake_refused` (`voice_switching`) |
| Voix | `voice.launch_opening.waiting`, `.health_unreachable` (une fois par série), `.not_ready` (`connection`, `waited_s`), `.skipped` (`already_opened` \| `voice_switch`), `.opened` / `.not_opened` (`state`), `.not_subscribed`, `.welcome_requested` (`outcome`, `spoken`, `requested_by`, `turn_id`), `.welcome_status_failed`, `.welcome_failed` (`code`) ; `voice.unattended_open` (`trigger` : `launch` \| `reopen`, `requests`, `state_after`) ; `voice.channel.wake_requested` / `.wake_ignored` (`voice_state`) |
| Control Center | `voice.wake.relayed` (`status`, `code`, `state`, `request_id`, `origin` : présence d'un `Origin`), `assistant.welcome.relayed` (`status`, `code`, `outcome`) ; page : console `[assistant] welcome_requested` / `welcome_request_refused` |

**[construit, Slice 04]** Capacités locales (`core.brain.symphonia.action.*`, identifiants et codes seulement, jamais un
argument ni un résultat) : `action.manifest` (`capabilities` : les noms annoncés), `action.capabilities_refused`
(`warning`, nom + code de chaque capacité que Symphonia a refusée), `action.received` (`action_id`, `capability`,
`turn_id`, `deadline`), `action.settled` (`status`, `code`, `duration_ms` ; `warning` quand ce n'est pas `ok`),
`action.expired` (reçue après son échéance, jamais commencée), `action.cancelled` (une action annulée en vol) et
`action.cancelled_all` (`reason` : `connection_lost`, `credentials_dropped`, `manifest_changed`, `closing` ; `count`),
`action.failed` (`error`, `exception_type` : défaut de Jarvis), `action.result_refused` (le serveur refuse le résultat,
réaction `ignore`, p. ex. `maestro_action_already_settled`) et `action.result_failed` (autre échec de l'envoi), tous
deux oubliés, `action.unavailable` (aucun exécuteur branché). `session_registered` porte maintenant les noms acceptés et
refusés. Côté serveur, les lignes `maestro action issued` / `settled` (contrat Symphonia § 8.6) portent les mêmes
`action_id`.

## 12. Requis, défaut, interdit

- **Requis** : mode explicite ; refus typés ; aucune réponse locale en mode assistant ; écho de session vérifié ;
  état publié au § 8 ; reprise automatique ; secrets hors de tout enregistrement ; une phrase d'adressage incertain
  non transmise est montrée au Chat, jamais perdue en silence (§ 5.6, D8) ; « Maestro » adresse comme « Jarvis »
  (règle du nom).
- **Défaut** : mode local ; bail 60 s, attente 25 s, sondage du tour immédiat puis toutes les 1 s, délai du tour 600 s, manifeste = la liste blanche
  (`memory_search` quand Core a une mémoire, `barehands` quand les modèles MediaPipe sont installés, sinon vide), marge
  d'échéance d'une action 1 s.
- **Interdit** : basculer de cerveau sur une panne ; rejouer un tour en local ; un identifiant en argument de
  commande ; suivre une redirection de rachat ; envoyer un jeton à une autre origine que celle configurée ; une jarre
  de cookies implicite ; un canal entrant sur la machine de la personne ; une capacité générique ; relayer un nom
  d'outil hors liste blanche ; accorder une confirmation locale à distance ; rejouer une action ; dire à voix haute
  ou annoncer par un toast une phrase mise de côté.

## 13. Répartition

| Slice | Dépôt | Possède |
| --- | --- | --- |
| 01 | les deux | ce contrat, le contrat Symphonia, `jarvis/domain/symphonia_assistant.py`, les fixtures |
| 02 | Jarvis | `jarvis/adapters/symphonia_brain.py`, `_brain_backend_from_env`, connexion et état dans Core (`/v1/health`) |
| 03 | Symphonia | routes de session, champ d'entrée, liaison de run, module `maestro` |
| 04 | les deux | canal d'actions, liste blanche, outils `maestro.*` — **construit** (`symphonia_capabilities.py`, `memory_search` de `CoreToolRouter`, sonde `attach_core_tools`) |
| 05 | Jarvis | `argparse` / `launch`, containment (§ 3), `/api/status`, interface, `launcher.json` v2 |
| 06 | les deux | route Back Brain refusée dans Core (§ 3), PA relu après un changement (§ 4), exploitation (§ 14), preuve de bout en bout |

## 14. Exploitation (opérateur)

Une seule section d'exploitation (les §§ 12 bis de la Slice 02 et 14 de la Slice 05 y sont fondues). Lancer Jarvis
comme application de l'assistant Symphonia, sans Desktop :

| Besoin | Commande / réglage |
| --- | --- |
| tout lancer (instance unique, focus, état) | `python -B -m jarvis launch --mode symphonia-assistant --symphonia-url <origine> [--state-file <chemin>]` (§ 9) ; un second lancement identique sort 0 |
| processus séparés (développement) | `python -m jarvis core --mode symphonia-assistant --symphonia-url <origine>`, puis `control-center` et `voice` avec les **mêmes** options (ou `JARVIS_ASSISTANT_MODE=symphonia` + `JARVIS_SYMPHONIA_URL` dans l'environnement de chacun) |
| identifiant | un Launcher Login Link fabriqué sur la machine de Symphonia : `python -m app.Displayer.backend.auth.launcher_link --port <port>` (10 minutes, usage unique, même `SYMPHONIA_APP_DATA_ROOT` que le serveur) ; dans `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` (fichier 0600 : le lien complet ou le jeton) ou déposé dans `<racine runtime>/symphonia-login-link` ; jamais en argument |
| renouveler une session expirée sans redémarrer | écrire un lien neuf dans le fichier `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` (relu toutes les 2 s tant que Core attend) ou dans la boîte (consommée), ou relancer `launch` (il dépose le lien dans la boîte) |
| revenir au mode local | ne rien passer (ou `--mode local`) : Jarvis d'avant, réglages enregistrés repris tels quels |
| bac à sable à côté du Jarvis vivant | `JARVIS_CORE_HOST=127.0.0.1`, `JARVIS_CORE_PORT`, `JARVIS_UI_PORT`, `JARVIS_REMOTION_SANDBOX_PORT`, `JARVIS_VISUALIZER_PORT` propres, `JARVIS_RUNTIME_DIR`, `JARVIS_DATA_ROOT` propres, `JARVIS_OPEN_BROWSER=0` ; jamais le Jarvis vivant |
| sans Symphonia (tests) | le faux serveur `tests/fakes/fake_symphonia.py` (`FakeSymphonia`, `mint_link()`) |

Core seul, par l'environnement (ce que fait `--mode` sur `core`) :

```bash
export JARVIS_ASSISTANT_MODE=symphonia
export JARVIS_SYMPHONIA_URL=https://symphonia.example.com     # http seulement vers 127.0.0.1 / localhost
export JARVIS_SYMPHONIA_LOGIN_LINK_FILE=/chemin/vers/lien.txt  # fichier 0600 : le lien complet ou le jeton
python -m jarvis core
```

Mode refusé (`JARVIS_SYMPHONIA_URL` absente, `http` vers une autre machine…) : le processus ne démarre pas, une ligne
`Jarvis: …` (ou `jarvis-launch: <code>: …` pour `launch`) et la sortie **2**. Rien n'est jamais répondu par le cerveau
local dans ce mode : un Symphonia injoignable donne une phrase d'erreur et l'état `degraded` (§ 4), et la reprise est
automatique — un redémarrage de Symphonia ne demande pas de nouveau lien (§ 2).

Ce que l'on lit pour diagnostiquer :

| Où | Quoi |
| --- | --- |
| Core `GET /v1/health` → `assistant`, Control Center `GET /api/status` → `assistant`, `launcher.json` / `--state-file` → `assistant` | l'état de la connexion (§ 8) : `connection`, `reason`, `message`, `next_attempt_at`, `attempts`, `pa` |
| `<racine runtime>/trace.jsonl` / `errors.jsonl`, `core.brain.symphonia.*` | la connexion, les tours, les actions (§ 11) |
| `ui.assistant_mode` | mode retenu par le Control Center (`mode`, `source`, `symphonia_origin`) |
| `agent.assistant_mode_skipped` | agent local non démarré (normal en mode assistant) |
| `agent.assistant_mode_refused` | une route de l'agent local a été appelée et refusée (`route`) : un Core resté en mode local, ou un client à corriger |
| `core.back_brain.assistant_mode_refused` | Core a refusé de créer une tâche Back Brain (§ 3) : un client à corriger |
| `settings.assistant_mode_locked` | un changement du cerveau ou de l'architecture vocale refusé (`settings`) |
| `voice.assistant_mode.contained` / `.stack_refused` | voix composée (`composition` : `duplex` par défaut ou `continuous_brain`) / refusée (Gemini Live en `continuous_brain`) ; `voice.assistant_mode.sleep_timer` : délai effectif de fermeture d'une séance (§ 5 bis) |
| `voice.live.delegation`, `voice.live.exchange` | Duplex : chaque délégation au PA (offerte, envoyée, réponse, panne) et chaque échange, réflexe compris (`answered_without_delegation`, § 5 bis) |
| `voice.assistant.generated`, `voice.reflex.decided` | ce que la voix a généré pour chaque réponse du PA et chaque réflexe (identifiants, provenance, durée, sans texte par défaut), et la porte du réflexe : [OPERATIONS.md](OPERATIONS.md), « Tracer ce que la voix a généré » (recette Windows comprise) |
| `ui.assistant_status_unavailable` / `_recovered` | le bloc `assistant` de Core n'a pas pu être relayé (code), puis de nouveau |
| `launcher.login_link_deposited`, `launcher.already_running`, `launcher.already_running_other_mode`, `launcher.ports_in_use`, `launcher.assistant_status` | lanceur (§ 9) : `trace.jsonl` (préfixe `launcher.`) et `<racine runtime>/logs/launcher.log` (sans préfixe) |

La page montre l'état de la connexion (§ 8) ; `GET /api/status` → `assistant` le donne brut.
