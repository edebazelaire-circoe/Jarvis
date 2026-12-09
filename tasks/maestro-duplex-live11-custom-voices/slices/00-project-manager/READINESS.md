# READINESS — Slice 00 (Project Manager, agent 0)

**Verdict : `READY`** pour les Slices 01 à 04 sur fakes et fixtures de wire ; **la preuve fournisseur réelle est une
lacune isolée (L1)** qui relève d'une décision Human (Q1). Rédigé le 2026-12-08 par agent 0 sur le VPS Linux, après un
audit indépendant du dépôt Jarvis (lecture parallèle, faits clés revérifiés par agent 0 à la source) et la lecture des
cinq pages fournisseur citées par le handoff.

## 1. État de départ (preuves)

| Objet | Constat |
| --- | --- |
| Jarvis | `origin/main` = `ab8ee20` (merge de `task/maestro-barge-in-and-sleep-timer`, voix et délégation, le 2026-12-08). Branche `task/maestro-duplex-live11-custom-voices` créée depuis ce point dans `~/Projects/Jarvis-worktrees/maestro-duplex-live11-custom-voices`. Jarvis n'a pas de `dev` : l'intégration cible `main`. |
| Tâches concurrentes | `task/maestro-barge-in-and-sleep-timer` : mergée dans `main` (elle est la base). `task/maestro-latency-navigation-home-app-store` : contenue dans la précédente. `wip/maestro-activity` : 3 commits S5 de la tâche latence, déjà présents dans `main` sous d'autres SHA ; pas de travail concurrent sur les fichiers ciblés. Aucune trace de `gpt-live-1.1`, `audio/voices`, custom voice ou prompt-to-voice dans aucune ref. |
| Symphonia | Aucun changement serveur requis par l'audit (le PA est atteint par le chemin `brain-turns` existant). Le dépôt n'est pas touché ; sa checkout est sur une autre tâche. |
| Drive | Serveur `gdrive` indisponible sur ce VPS : l'archive n'a pas pu passer `to-do` → `current` (lacune L3). |
| Task Type | Sans objet : la tâche est exécutée par un agent de code local (`handle-task`), pas par le runtime Work. `task_type` reste `null`, rien n'est inventé. |
| Accès fournisseur | Aucune clé OpenAI dans l'environnement du VPS (`OPENAI_API_KEY` absente). Les tests réels opt-in (`JARVIS_LIVE_OPENAI=1`, `tests/integration/test_live_openai*.py`) ne peuvent pas tourner ici (lacune L1). |
| Baseline | 164 tests unitaires Live/containment/délégation verts sur `ab8ee20`. |

## 2. Contrat fournisseur relu le 2026-12-08 (écarts avec le handoff en gras)

- Modèle `gpt-live-1.1` (snapshot unique), endpoint Live `v1/live/sessions` ; pas d'API Realtime. 0,05 $/min actif,
  0,02 $/min en standby (WebRTC seulement). Écoute pendant qu'il parle ; limites de sessions concurrentes séparées de 1.0.
- Création de voix : `POST /v1/audio/voices`, JSON `{type:"prompt", name, prompt, model:"auto", script_hint?}`.
  **Le champ de description s'appelle `prompt`, pas `description`.** `script_hint` ≤ 2 000 caractères (vide ou trop
  court refusé). Réponse `{object:"audio.voice", id:"voice_…", name, created_at, type:"prompt", prompt}`, sans audio.
  Chaque appel crée une voix ; **100 voix prompt par organisation** ; création gratuite.
- **Aucune API documentée pour lister, supprimer ou pré-écouter une voix** : la persistance locale est la seule source
  de l'inventaire, et l'écoute est une session GPT-Live ordinaire (facturée).
- **Création incompatible ZDR.** Les générations GPT-Live restent éligibles ZDR.
- **Voix prompt acceptées par GPT-Live seulement** (pas TTS, Realtime, Chat Completions). Les exemples du guide
  utilisent `gpt-live-1` ; le schéma de création de session accepte `gpt-live-1.1` et `{id}` : à prouver en réel (L1).
- Session : `audio.output.voice` = nom intégré (enum, contient `marin`, `cedar`, `ash`… déjà utilisés par Jarvis) ou
  `{"id":"voice_…"}` ; fixé au démarrage, **un changement de voix = une nouvelle session**. Le guide demande de remettre
  la description de la voix dans `instructions` pour l'interprétation.
- Délégation client : `session.delegation.created` sans texte ; appends `thinking` / `commentary` / `instructions` avec
  `delegation_id` (ou `null` pour le contexte de session) ; **limite fournisseur 500 _tokens_ par append** — la borne
  locale de Jarvis (500 _octets_, segments de 450 o) est plus stricte et reste valable. Pas d'événement d'annulation :
  l'interruption de la parole ne stoppe pas le travail délégué.
- Pas d'événement de fin de tour ni de « done » audio : transcripts `session.{input,output}_transcript.delta` horodatés.

## 3. Réconciliation par Slice (audit indépendant, puis comparaison au handoff)

### 01 — Live 1.1
`gpt-live-1` est codé en dur dans 7 sources : refus du modèle et payload littéral (`openai_live_frontend.py:255,264,312`),
contrôle de l'écho `session.started` (`:383`, un écho `1.1` tuerait la session), `voice_composition.py:64`, registre
de capacités (`voice_capabilities.py:168-176`), classement du catalogue (`model_catalog.py:46`, `gpt-live-1.1` tomberait
en `text`), défaut `live_frontend_session.py:140`, benchmark. ~15 tests et 3 fixtures l'épinglent. Transport WebSocket
seul (`session.start`), compatible avec 1.1 d'après le schéma. Conforme au handoff.

### 02 — Duplex assistant, PA seul Core
`contained_voice_settings` (`assistant_containment.py:49-64`) retire le choix et force `continuous_brain` ; `app.py:1356+`
refuse toute autre composition ; `voice_arch`/`voice_architecture` verrouillés (409). Le chemin
`LiveDelegationController._dispatch_brain_turn` (`brain_orchestration=true`) soumet déjà la transcription accumulée à
`submit_brain_turn` (corrélation `live:<conv>:<delegation_id>`, dédup), la réponse revient par `brain.speech.requested`
→ SpeechScheduler → appends `commentary` ; le chemin `speculative_analysis` reste refusé (409) par Core. Points
nouveaux non vus par le handoff : **(a)** en mode assistant `maestro_sleep_timeout` (300 s) remplace l'`idle_timeout_s`
Duplex (`app.py:1410-1426`) : une session WebSocket ouverte est facturée en actif tout ce temps ; **(b)** l'accueil et
les annonces spontanées du PA passent par `speak()` → `commentary` hors délégation (`delegation_id` null) ; **(c)** le
prompt Live (`live_prompt.py`, `jarvis.live.duplex.v4`) se présente comme « JARVIS », pas Maestro.

### 03 — Voix originales
Aucun code existant. Clé serveur par `credentials.secret_for(settings,"openai")` ; client REST réutilisable
`jarvis/adapters/openai_http.py` (`OpenAIHTTP.post_json`, déjà utilisé par `openai_tts.py`). Les voix sont stockées
dans le **JSON** `control-center-settings.json` (`voice_stack_settings.openai_realtime.voice`), pas en SQLite : aucune
migration de schéma. Trois validateurs refuseraient un id custom (`voice_stack.coerce:540`, `control_center.py:5976`,
miroir `realtime_voice`). L'adaptateur envoie la voix en chaîne : il faut l'objet `{id}`.

### 04 — Réglages
JavaScript sans framework dans `jarvis/runtime/control_center.html`, section « Voix & transcription » (`voice_output`),
schéma `voice_settings_schema.py`, `GET/POST /api/settings`. Conforme.

### 05 — Convergence
Tests opt-in réels existants (`JARVIS_LIVE_OPENAI=1`) ; la recette réelle se fait là où une clé existe (Q1).

## 4. Plan d'exécution

| Slice | Exécutant | Fichiers possédés | Dépend de |
| --- | --- | --- | --- |
| 01 | sous-agent A | `openai_live_frontend.py`, `live_frontend_session.py`, `voice_composition.py` (contrôle modèle), `voice_capabilities.py`, `model_catalog.py`, benchmark, tests/fixtures Live, docs voix | 00 |
| 02 | sous-agent B | `assistant_containment.py`, `voice_composition.py` (composition assistant), `live_delegation.py`, `live_prompt.py`, `app.py` (mode assistant), `docs/symphonia-assistant-mode.md`, tests containment/délégation | 01 |
| 03 | sous-agent C | nouveau service de profils de voix, `openai_http` (appel), objet `voice` de l'adaptateur, validateurs de voix (`voice_stack.py`, `control_center.py` côté API), tests | 02 (séquentiel : partage l'adaptateur et `app.py`) |
| 04 | sous-agent D | `control_center.html` (section voix), `voice_settings_schema.py`, endpoints de 03, tests UI | 03 |
| 05 | agent 0 + QA | recette, scripts, docs, LOG | 04 |

Ordre conservateur du handoff gardé (01 → 02 → 03 → 04 → 05) : 02 et 03 touchent tous deux l'adaptateur Live et
`app.py`. Chaque Slice : `code-review` + `qa-verification` par agent 0 ; `agent-trace-analysis` en 02 (prompt et routage).

## 5. Décisions provisoires du PM (révisables par le Human)

- **PM-D1** — Duplex accepte `gpt-live-1` et `gpt-live-1.1` ; le défaut devient `1.1` ; un `gpt-live-1` enregistré en
  mode local est respecté, jamais réécrit.
- **PM-D2** — La borne locale de 500 octets par append est gardée (plus stricte que les 500 tokens fournisseur) et
  documentée comme telle.
- **PM-D3** — Inventaire des voix custom persisté dans `control-center-settings.json` (id, nom, prompt, date), clés
  jamais écrites ; un id custom n'est accepté que s'il est dans cet inventaire. Création uniquement sur action explicite,
  jamais au démarrage d'une session.
- **PM-D4** — Changer de voix redémarre la session Live (contrat fournisseur) avec le même Core et la même conversation
  PA ; en cas d'échec le profil précédent reste actif.
- **PM-D5** — La description de la voix est ajoutée aux `instructions` Live comme consigne d'interprétation, séparée
  des règles métier, et la voix est présentée comme synthétique.

## 6. Lacunes et questions au Human

- **L1 / Q1 — Accès fournisseur réel.** Sans clé sur le VPS, ni la session 1.1 réelle, ni la création d'une voix, ni
  l'objet `{id}` sur 1.1 ne sont prouvés ici. Les Slices avancent sur fakes ; la preuve réelle se fait soit sur le VPS
  si le Human y dépose une clé de projet, soit sur Windows (HV).
- **Q2 — Retour arrière en mode assistant** : Duplex par défaut avec `continuous_brain` choisissable dans les réglages,
  ou Duplex imposé (retour par configuration seulement).
- **Q3 — Échanges réflexes et PA (O02)** : non transmis au PA en v1 (gardés en trace locale), ou résumés au PA dans le
  tour délégué suivant.
- **L2 — Coût de veille** : en WebSocket il n'y a pas de standby ; la session Duplex ouverte pendant
  `maestro_sleep_timeout` est facturée en actif (0,05 $/min). Traité en 02 (mesuré et documenté) ; WebRTC hors périmètre (P02).
- **L3 — Drive** : déplacement de l'archive à faire par le Human.
