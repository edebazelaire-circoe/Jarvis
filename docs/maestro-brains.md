# Cerveaux de Maestro — face client

**Source de vérité : le contrat Symphonia `docs/concepts/maestro-brains.md`** (dépôt Symphonia, tâche
`maestro-brains-v1`). Cette page ne fait que situer la face client ; elle ne redit pas le fil.

## Ce qui existe (Slice 01)

- `jarvis/domain/maestro_brains.py` — domaine pur, objets fermés, mêmes bornes que Symphonia :
  - `BrainsSnapshot` / `BrainBinding` : la lecture de `GET /api/maestro/brains`, les quatre rôles dans l'ordre
    `voice`, `speech`, `task`, `ui`, chacun avec le nœud du graphe qu'il est (`maestro_brain_id` : `voice`, `luna`,
    `core`, `tool_brain` — **Speech remplace `luna`**, Task est le PA, UI est `tool_brain`), son agent Symphonia, son
    état (`bound`, `unbound`, `disabled`, `unavailable`, `client_owned`) et son `fallback` ;
  - `SpeechAnnouncement` / `SpeechPublication` : une annonce du long-poll de genre `speech_publication`
    (`mode` `silent_context` ou `speak`, `verbatim` exceptionnel, `supersedes`) ;
  - lecture des raisons de disponibilité (Slices 02 et 05 : `events_module_missing`, `speech_module_missing`,
    `task_reports_not_subscribed`, `ui_failures_not_subscribed`, `session_openings_not_subscribed`, `ui_requests_not_subscribed`, `maestro_session_absent`,
    `maestro_ui_capabilities_missing`) et des clés de réglages par rôle (`ROLE_SETTING_KEYS` : Speech
    `rebrief_max_items`, UI `max_mutations_per_run`, `preferred_forms` ; nommées, jamais revalidées ici) ;
  - `VoiceObservation` + `observations_request` : ce que Voice a réellement dit ou entendu (`confirmed` /
    `estimated`), à envoyer par `POST /api/maestro/sessions/<id>/observations` (route bâtie par la Slice 02).
- `tests/fixtures/maestro_brains/` — copies conformes des fixtures Symphonia ; `tests/unit/test_maestro_brains_wire.py`.

## Compatibilité

`symphonia_assistant.Announcement` reste un objet fermé : une annonce qui porte `publication` n'y entre jamais. Depuis
la Slice 03, `ActionsPoll` range les annonces `speech_publication` à part (`publications`, lues par
`SpeechAnnouncement`) ; elles ne rejoignent donc jamais la voie historique de la prose. Une publication hors forme est
écartée seule (`rejected_announcements`). Les annonces `delegated_mission_report` sont inchangées (voie de
compatibilité, ci-dessous).

## Pont Voice / Speech (Slice 03) — [construit] [éprouvé sur un vrai Speech Brain, GPT-Live simulé]

Contrat : Symphonia `docs/concepts/maestro-brains.md` § 5.2 (sémantique client), § 5.4 / § 5.7 (observations), § 5.8
(re-briefing). Décisions D003 (Voice formule), D005 (trois issues), D006 (corrections explicites), D007 (pas de
compacteur : Speech re-briefe), D009 (Speech observe ce que Voice a vécu). Voice n'exécute rien ; aucun échange réflexe
ne monte au PA (décision Duplex Q3) : une observation va à la Speech Projection, jamais au fil du PA.

### Chaque publication, une seule voie

| Publication | Côté Core (`SymphoniaPersonalAssistantBrainBackend.next_notices`) | Côté Voice, Duplex (GPT-Live) | Côté Voice, `continuous_brain` (Realtime) |
| --- | --- | --- | --- |
| `silent_context` | notice `channel: quiet_context` → `BrainOrchestrator.announce_context` → `brain.context.requested` (jamais `brain.speech.requested`) ; rendue **aussitôt**, même pendant un tour | `SpeechScheduler` → `LiveFrontendSession.append_briefing` → `session.thinking.append` (rien n'est dit) | `RealtimeFrontendSession.append_briefing` → message de contexte **sans** `response.create` |
| `speak` | une parole `result` (même ordonnanceur, même garde, même coupure qu'une réponse du PA), texte = les faits en phrases ; `work_id = speech_publication:speak:<announcement_id>`, `supersedes_key = speech:<candidate>` ; échéance = `expires_at` | `session.commentary.append` encadré par `LIVE_SPEAK_FRAME` (« avec tes propres mots… ce n'est pas un texte à lire ») | dit tel quel (Realtime lit la parole du cerveau) |
| `speak` + `verbatim` | idem, texte = `content` exact, `work_id = speech_publication:verbatim:…` | commentary encadré par `LIVE_VERBATIM_FRAME` (« mot pour mot ») | dit tel quel |

Un `speak` de Speech part sur GPT-Live **en contexte de session** (`delegation_id: null`), jamais sur la délégation
du dernier tour de la personne que Core lui donne pour source : ce tour peut parler d'autre chose (E2E de la Slice 07 :
le rapport d'une facture partait comme mise à jour de « ajoute du sucre vanillé »). Il ne compte pas non plus comme
résultat de cette délégation (`LiveFrontendSession.speak`).

Règles de la boîte (`jarvis/domain/speech_bridge.PublicationInbox`, domaine pur) :

- **`supersedes`** : les candidats nommés encore en attente sont retirés ; la correction **hérite de leur emplacement
  de parole** (`supersedes_key`) — l'ordonnanceur remplace alors la parole pas encore commencée (règle existante) ; la
  ligne de briefing dit « corrige et remplace : « ancien sujet » » (le contexte du fournisseur ne s'efface pas).
- **`expires_at`** : passée à la réception ou à la remise → jamais remise (`speech.dropped expired` / `speech.expired`) ;
  sinon l'échéance de la parole (`ttl_s`, bornée à 1 h).
- **Doublons** : même `announcement_id` → ignoré ; même candidat, même voie, même contenu → pas redit (`duplicate`) ;
  version que Voice a **confirmé** avoir dite en entier → `already_spoken`.
- **Ordre** : les contextes discrets passent même pendant un tour de la personne chez le PA ; les paroles attendent
  sa réponse (comme les annonces historiques). Un lot de contextes discrets (re-briefing) devient **un** contexte
  discret de ≤ 4 000 caractères par texte, aucune ligne perdue — jamais un monologue.

### Une séance neuve démarre briefée

GPT-Live se compacte seul et une séance fermée (veille) perd son contexte. La boîte garde un **briefing permanent**
(≤ 24 sujets encore valables, corrigés retirés, échus oubliés) ; Core l'ajoute au contexte de conversation
(`GET /v1/conversations/<id>/context`, clé `speech_briefing`) et `selected_voice_context` le place en premier message
`developer` de la séance (≤ 3 000 octets, lignes entières ; avec lui, les tours récents partagent le budget de 8 192
octets du démarrage GPT-Live). Une Voice au repos ne reçoit pas `brain.context.requested` : la séance suivante l'a au
démarrage. Le re-briefing de Symphonia (§ 5.8, à chaque nouvelle Maestro Session) arrive, lui, comme contexte discret.

### Ce que Voice a vécu repart à Speech (observations)

`SpeechObservationFeed` (`jarvis/core/speech_observations.py`) lit le registre vocal canonique de Core
(`VoiceLedgerService.add_observer`, branché par la capacité `attach_voice_ledger`) — la même évidence que l'historique :

- `voice_output` à la clôture d'une parole : texte confirmé (Realtime) ou transcription de sortie du fournisseur
  (GPT-Live) → `confirmed` ; coupée (`VoiceLedgerService.speech_was_cut`, la règle de `interrupted_speeches`) →
  `interrupted: true`, texte entendu estimé au prorata (`estimated`) ; sinon texte voulu (`estimated`). Une parole de
  publication porte `announcement_id` + `candidate_id` : Speech la marque `spoken` (confirmée, non coupée) et ne la
  republie pas ; la boîte locale la note aussi (`already_spoken`).
- `user_heard` à la clôture d'une transcription de la personne (validée, suivie d'une autre, ou séance arrêtée).
- Seulement la séance vocale courante, une fois par énoncé ; regroupées 1 s, **≤ 32 par envoi**
  (`POST /api/maestro/sessions/<id>/observations`) ; refus ou perte → `observation.post_failed`, abandonnées (route
  idempotente) ; file bornée à 256.
- **Rien ne part tant que le rôle Speech n'est pas `bound`** (relu à chaque enregistrement puis toutes les 30 s ;
  `brains.speech_role`) : le texte de la personne ne quitte pas le poste sans destinataire.

« Remplacée » (`superseded`) et « échue » ne voyagent pas : Speech les connaît déjà (c'est lui qui les décide) ; une
parole retirée par l'ordonnanceur de Voice n'est simplement jamais rapportée comme dite.

### Journal (jamais un fait ni un texte)

Core : `core.brain.symphonia.speech.received` / `dropped` (`outcome` : `queued`, `revised`, `expired`, `duplicate`,
`already_spoken` ; `withdrawn`), `speech.relayed` (voie, emplacement), `speech.expired`, `speech.duplicate`,
`observation.posted` (`accepted`) / `post_failed` / `dropped`, `brains.speech_role` ; `core.brain.context_relayed` /
`context_dropped`. Voice : `voice.speech.briefing_appended` / `briefing_failed` / `briefing_unsupported`. Registre :
`voice.ledger.observer_failed`.

### Preuves

`tests/unit/test_speech_bridge.py` : chaque voie, correction + emplacement, échéance, doublon / déjà dit, cadre Live,
ordonnanceur (injecté, jamais dit ; séance sans contexte discret ; échec), budget du briefing de démarrage, observations
(confirmée, coupée, entendue, Speech non lié, lots de 32), lecteur fautif du registre, long-poll → notices pendant un
tour, rafale de re-briefing, envoi des observations seulement lié, vrai Core de bout en bout, Realtime sans réponse.
**Trace réelle (2026-12-09)** : un vrai Speech Brain (Haiku, Symphonia de la tâche) réveillé par un vrai
`assistant.task.reported.v1` `needs_user` a publié `SPEAK` (`open_question`) ; le vrai client l'a remis comme parole
`result` portant la publication, l'ordonnanceur l'a confiée à la séance Live (fournisseur simulé) en commentary
encadré ; l'observation `confirmed` est revenue et Speech a marqué l'item `spoken` ; une nouvelle Maestro Session a
reçu le re-briefing en `thinking` seulement. **Non prouvé ici** : le comportement du vrai GPT-Live face au cadre
« avec tes mots » / « mot pour mot » et au `thinking` (recette Windows de la tâche Duplex).

### Un affichage qui échoue est dit, une fois (Issue I-06)

Symphonia abonne toujours Speech à `maestro.ui.failed.v1` (intention requise, contrat § 3.4 et § 5.9) : quand l'UI
Brain (ou son filet `ui_brain_no_report`) n'a pas pu montrer ce que la personne a demandé, Speech publie `SPEAK` une
fois (`ui:<request_id>` : ce qui n'a pas pu s'afficher, l'échec portant le `subject` de la demande, et le repli —
Voice le dit de vive voix), sauf si Voice l'a déjà dit. Côté Maestro, **rien de neuf** : c'est une publication comme
les autres, remise par la même voie (Core → Voice `commentary`). Seule la lecture des rôles connaît une raison de plus,
`ui_failures_not_subscribed` (« L’agent n’est pas encore abonné aux affichages qui échouent »), lue par
`maestro_brains.READINESS_REASONS` et dite par le graphe (`maestro_brain_graph.DEGRADED_WORDS`). Fixtures
`brain_states.json` (cet état) et `ui_events.json` (l'échec porte `subject` et `origin`) : copies à l'octet de Symphonia.

### La voix s'ouvre depuis le contexte injecté (tâche `maestro-speech-owns-voice`, Slice 11, design 06 § 5, D2)

Quand Speech est lié, la réponse d'enregistrement porte un `voice_context` (`maestro.voice_context.v1`, ≤ 2000 octets, texte
déjà rédigé par Speech : notes, « à évoquer dès l'ouverture », dernier échange). `VoiceRecap` (`symphonia_assistant.py`) en est le
miroir validé (fixture `voice_recap.json`, copie à l'octet) ; un contexte hors contrat est écarté et tracé
(`voice_recap_rejected`), jamais au prix de la connexion. `speech_briefing()` rend le contexte d'ouverture d'abord, une ligne
vide, puis les éléments permanents ; `selected_voice_context` le sert en premier dans les 3000 octets du briefing (les tours
récents gardent le reste du budget de 8192). Speech lié et contexte reçu (`opens_by_voice`) : la garde d'accueil de Core ouvre un
tour système `OPENING_BY_VOICE_TURN_TEXT` (issue `opened_by_voice`) ; le backend n'envoie RIEN au PA et émet la seule parole
`speech_opening:<launch_id>` (texte `identity.opening.text`, cadre `identity.opening.frame` sur GPT-Live, détenus par Symphonia) : la voix accueille aussitôt, puis évoque le
point « à évoquer » s'il y en a un (règle du prompt `maestro.live.assistant.v2.4`). Journal : `voice.launch_opening.greeted`
(`bind_to_request_ms` ; le premier son se lit à `voice.latency.output_first_write` du même `work_id`). Speech non lié, séance
non ouverte ou demande de la page : l'accueil du PA d'aujourd'hui (L7). Raison de disponibilité ajoutée :
`session_openings_not_subscribed` (Speech sans réveil actif sur `maestro.session.opened.v1`).
Le récapitulatif n'est dit qu'une fois (correctif du 2026-12-12, trace `jvl_c51fde65`) : une fois la parole d'ouverture mise en file,
un contexte discret dont tous les candidats sont `recap:*` n'est pas réinjecté (`voice.speech.briefing_dropped`, code
`recap_already_in_opening_context`) ; GPT-Live le prenait pour un tour et répondait seul (« Je prends note… Je regarde ça »). Le
fournisseur n'a aucun indicateur « sans réponse » sur `session.thinking.append` : la règle « un ajout discret est une note, jamais
un tour » est au prompt `maestro.live.assistant.v2.4` (prouvée par un test de texte seulement ; la preuve vocale reste à faire).

### Speech pour tout : aucun contenu de Brain sans briefing (tâche `maestro-speech-owns-voice`, Slices 05 et 07) — [construit] [éprouvé sur un vrai Core et un vrai Symphonia, GPT-Live simulé]

**Règle.** Speech lié ET tour rendu avec `speech_owned: true` (drapeau de la réponse du tour, `TurnOutcome.speech_owned`) :
le texte du PA n'est plus jamais une parole. `SymphoniaPersonalAssistantBrainBackend._settle_success` rend `COMPLETED`
(`public_summary` : l'écran et l'historique) et **aucun** `SPEECH` ; la voix de ce tour est le briefing de Speech
(publication `speak`). Un échec rendu avec le même drapeau est dit de même par Speech (`FAILED` sans `SPEECH`). Sinon
le chemin d'aujourd'hui, octet pour octet : Speech non liée (L7), drapeau absent (Symphonia d'avant), ou panne qui
empêche tout compte rendu (Symphonia injoignable, refusée) : la phrase d'erreur de Core reste, la personne doit
entendre que rien n'a marché. Un drapeau reçu alors que Speech n'est plus liée n'ôte pas la parole à Core
(`turn.speech_owned_unbound`, avertissement).

**Annonce de capacité.** Chaque appel à Symphonia porte `X-Maestro-Features: speech_owned` (protocole 1 inchangé, aucune
version de fil neuve, aucun descripteur de capacité : un descripteur serait vu par le PA comme un outil `maestro.*`).
Un Symphonia qui ne reçoit pas l'en-tête n'envoie pas le drapeau.

> **Retiré par `maestro-fluid-conversation` Slice 12 (G1-G4, 2026-12-16).** La voix ne délègue plus : chaque tour de parole fini part
> tel quel à Symphonia (§ *La voix converse seulement (S12)* ci-dessous), le PA ne parle jamais à la voix, Speech seul la nourrit.
> Ne subsistent de ce chapitre que : le drapeau `speech_owned` (un échec / une réponse que Symphonia confie à Speech), le cadre
> de point d'étape `LIVE_PROGRESS_FRAME` (les points d'étape viennent de Speech) et le repli de Core quand Speech n'est pas
> liée. **Supprimés** : l'accusé neutre (`NEUTRAL_ACK_TEXT`), le rythme `ProgressPacer` et `progress.said`, la réponse directe
> (`direct_answer:<corrélation>`, `DirectAnswerKeeper`, `arm_direct_answer_replay`, `DIRECT_ANSWERS_STALE_HEADER`, raison
> `direct_answer_late`), l'attente d'un « tour en vol » avant une parole de Speech (`announcement.held`, `_turns_in_flight`).

**L'attente de Voice (L6, remplacée par F5, Slice 06).** *[Historique, retiré en S12]* Pendant que le PA travaille, Voice reçoit par les notices du
backend (`next_notices`, rendues aussitôt, même pendant le tour) :
1. un **acquittement neutre** (`NEUTRAL_ACK_TEXT`, `speech_bridge.py`) : contexte discret (`thinking`, jamais une
   parole) : la demande est partie, un briefing suivra, n'invente rien. Texte fixe, aucun mot de Task ;
2. de VRAIS **points d'étape** (§ *Points d'étape réels* ci-dessous) si le tour dure. Les accusés réflexes sans contenu
   (`REFLEX_TEXTS` « Je m'en occupe. » / « Je suis toujours dessus. », `speech_reflex:*`, `LIVE_REFLEX_FRAME`,
   `reflex_ack_delay_s`, `still_on_it_delay_s`, `reflex_wanted`) ont été **retirés** ; il ne reste que le mot de la voix elle-même
   après la délégation (son prompt). Jamais pour un tour tapé, jamais Speech non liée.
3. le **briefing** de Speech (publication `speak`) ; à l'échéance dure, la publication de repli
   (`fallback: speech_deadline`) est faite par l'hôte Symphonia (Q4 = C), arrive comme n'importe quelle publication :
   Jarvis n'invente jamais un contenu.

**Règles de Live** (détenues par Symphonia, voir [voice-profiles.md](voice-profiles.md) § 3.1) : voir § *Voix conversationnelle (S4)*
ci-dessous ; la règle « le contenu d'une réponse n'arrive que par un briefing de Speech » (v2) est remplacée par F2/F3
(task `maestro-fluid-conversation`). Un commentary « Point d'étape » = UNE phrase très courte, celle de Symphonia, sans rien ajouter.

### Voix conversationnelle (S4, task `maestro-fluid-conversation`, F3-F5)

- **Prompt v3** : la voix EST la conversation. Elle répond seule à tout ce que la conversation et son contexte permettent
  (bavardage, relance, reformulation, question dont la réponse est dans les notes de contexte), répond d'abord puis pose au plus
  une question, ne délègue que pour lire une donnée qu'elle n'a pas, agir, ou corriger/compléter un travail en cours. Délégation
  d'abord, une phrase de confirmation (v3.1, § S8 ci-dessous), aucune promesse de travail sans délégation (`live_promise_guard`) : inchangés. Pendant le travail la
  conversation continue ; un commentary est la réponse OU un point d'étape, dit tel quel, sans rien ajouter.
- **Filtre des acquiescements** (`jarvis/domain/backchannel.py`, appliqué dans `LiveDelegationController._dispatch_brain_turn`) :
  une demande qui n'est QUE faite de mots de la liste (ouais, oui, ok, allô, mm, hum, d'accord, vas-y, voilà, merci, bonjour…,
  au plus 5 mots, expressions comprises) n'est jamais déléguée ; trace `voice.live.delegation status=backchannel_not_delegated`
  et une note discrète (`thinking`) à la voix. Un mot hors liste (« non », « et », « annule », « ouvre… ») rend la phrase délégable.
- **F4, la suite arrive au PA** (`adapters/symphonia_followups.py`) : le PA Home n'accepte qu'un tour à la fois (barrière
  `assistant_turn_running`) et Symphonia n'a pas de message de suite livré au tour en cours pour le Home. Un tour de la personne qui
  arrive pendant un tour du PA attend donc (`followup_queued`) et part, fusionné avec ceux qui le suivent dans l'ordre
  (`followup_merged` / `followup_started`), dès que le tour en cours est rendu. Rien n'est perdu ; la réponse du tour fusionné est
  dite une seule fois.
- **Accusés** : retirés en Slice 06 (§ *Points d'étape réels* ci-dessous) : plus aucun accusé sans contenu.
- **Mesure** : `voice.live.turn_first_audio` (fin de parole du fournisseur, `input_audio_buffer.speech_stopped` → premier audio ;
  `kind` = `chit_chat` | `delegated` | `relayed`) ; le banc `scripts/maestro_conversation_report.py` en tire la cible « bavardage < 1,5 s ».

### Correctifs de la première séance réelle (S8, task `maestro-fluid-conversation`, 16/12/2026)

Retour du Human : « encore beaucoup d'erreurs, saccadé, Alfred très silencieux, l'orbe passe trop vite au violet, je n'ai pas
été entendu quand j'ai longuement expliqué ». Huit défauts, cause et correctif de chacun :

- **Réponse directe perdue** : la réponse n° 2 (11:34:50) arrivait quand le tour n° 3 avait déjà commencé (11:34:50.114) ; la
  décision 48 la retenait pour le cerveau (`held_for_brain`) mais aucun tour ne la reprenait, filet de 120 s : jamais dite. Une
  réponse directe (`direct_answer:<corrélation>`) n'est plus jamais retenue (`SpeechScheduler`, raison `direct_answer_late`) ni
  remise à un autre tour (`BrainService._take_pending_replies`) : la voix la dit, liée à sa délégation. Le banc ne dit plus
  « séance fermée » pour une séance restée ouverte.
- **Longue explication jamais déléguée** : la voix répondait « Hum », « D'accord » et le texte ne partait pas ; de plus la demande
  en attente était bornée à 256 fragments (des mots) : le début d'une explication de 1600 caractères tombait. Plafond relevé
  (4096 fragments, 32 Ko) ; prompt **v3.1** (tout ce que la personne explique pour le travail est délégué en entier, une
  écoute seule ne suffit pas) ; filet déterministe `live_promise_guard.LONG_TURN_*` : après 4 s de silence, ≥ 240 caractères et
  aucune délégation, la Voix délègue elle-même (`voice.live.delegation status=forced_by_long_turn`, trace
  `voice.live.long_turn_forwarded`). Le filet de promesse reconnaît aussi « je confie / je crée / je note… dès que c'est fait ».
- **Parole hachée** : GPT-Live (`/v1/live/sessions`) n'a AUCUN réglage de détection de fin de tour dans `session.start` (le VAD
  `server_vad` / `semantic_vad` du Control Center ne vaut que pour la pile OpenAI Realtime). Le seul levier est le prompt v3.1 :
  silence complet pendant qu'on explique ou qu'on hésite (« Hum », « D'accord », « Oui » interdits en cours de parole).
- **Voix muette après délégation** : la règle « au plus un mot » est remplacée (v3.1) : la voix confirme en une phrase ce
  qu'elle a compris et laisse la conversation ouverte (« Très bien, ce sera fait. Voulez-vous faire autre chose en attendant, ou
  que je vous prévienne quand ce sera terminé ? »), sans jamais promettre sans déléguer.
- **Orbe** — décision du Human (16/12/2026) qui **remplace** celle du 13/12 (« l'orbe reste en réflexion jusqu'à la réponse
  dite ») : le violet (`thinking`) ne signifie que « GPT-Live lui-même est occupé » (connexion, réponse en cours, appel de
  délégation). Quand la voix a tout délégué et que seul le PA travaille en arrière-plan, l'orbe est **bleue** (`waiting`) : la
  personne peut parler, la voix peut répondre. Raison : un violet qui dure 30 s dit « ne me dérangez pas » alors que la voix est
  libre. Mécanique : `VoiceRuntime._displayed` ne dérive plus le violet de `_brain_working` / `_brain_busy` (qui restent tracés
  dans `voice.visual`) ; le violet demandé à la délégation retombe en bleu après `THINKING_BRAIN_GRACE_S` (3 s) si la voix n'a
  pas pris la parole. Aucun indicateur de fond n'est ajouté (à concevoir avec les standards UX avant tout nouvel élément).
- **« Sleep » en pleine conversation** : `voice.lifecycle.state` n'est pas l'état de la voix mais la projection du Control Center
  (`.voice_runtime`, `.voice_heartbeat`, réécrits chaque seconde). Une lecture qui tombait pile sur le remplacement (Windows) ou
  sur le repli tronqué lisait « pas d'état » et projetait `sleep` / `starting` pendant ~1 s alors que la voix était active (aucun
  audio ni transcript perdu : `voice.visual` et les échanges sont continus). `ControlCenter._read_voice_file` retente puis garde
  la dernière valeur lue 3 s.
- **`voice.live.turn_first_audio` jamais émis** : le fil GPT-Live n'émet aucun évènement de début / fin de parole, donc le repère
  n'était jamais posé. Faute de VAD fournisseur, la fin de parole est le dernier mot transcrit (`end_source:
  last_user_transcript`, un majorant) ; si le fournisseur annonce un VAD, il reste l'autorité (`end_source: provider_vad`).
- **`voice.live.speech_truncated channel=thinking`** : le verrou de lecture posé par un barge-in n'était levé qu'à la prochaine
  parole demandée ; il coupait aussi les notes de contexte (`thinking`, ~800 octets perdus 3 fois). Seul un append PARLÉ
  s'arrête sous le verrou.

### Points d'étape réels (S6, task `maestro-fluid-conversation`, F5) — *rythme retiré en S12 : il est chez Symphonia*

Pendant un tour du PA, la personne entend ce qui se passe vraiment, brièvement, au lieu d'un accusé vide. **Aucun appel de
modèle** : les faits viennent de Symphonia (voir Symphonia `docs/concepts/maestro-brains.md` § 15.4).

- **Les faits.** Le sondage `pending` d'un tour porte, si le journal du tour a une étape à contenu, `progress: {seq, label, steps,
  source, elapsed_ms}` : `label` = la phrase que le PA a écrite pour l'action qu'il vient de décider (`explanation`), ou le mot de
  l'hôte pour la ressource lue ; `seq` grandit à chaque étape. `TurnProgress.parse` (`symphonia_assistant.py`) ignore un `progress`
  illisible, jamais une erreur de tour.
- **Le rythme** (`jarvis/domain/progress_pacing.ProgressPacer`, un par tour, appelé à chaque sondage `pending` par
  `SymphoniaPersonalAssistantBrainBackend._offer_progress`) : jamais avant `progress_first_after_s` (8 s) de tour ; au plus un
  par `progress_every_s` (10 s) ; le DERNIER point connu au moment de parler (les intermédiaires sont sautés, jamais mis en file :
  jamais empilés) ; jamais deux fois le même `seq` ni les mêmes mots ; au plus 4 par tour ; `close()` dans le `finally` de
  `_follow` : plus rien dès que le tour est rendu, échoué, arrêté ou annulé. Tour tapé ou de Core : aucun.
- **La parole.** Une notice `kind: progress`, `work_id` `speech_progress:<seq>:<hash>`, emplacement `speech_progress:slot:<hash>`
  (le plus récent remplace celui qui n'a pas démarré), TTL 8 s. Sur GPT-Live le commentary est encadré
  (`LIVE_PROGRESS_FRAME` : « Point d'étape… dire en UNE courte phrase, ce qui suit et rien d'autre ») et la session ne le compte
  ni comme résultat de délégation ni comme accusé ; sur Realtime il est dit tel quel. `NEUTRAL_ACK_TEXT` ajoute : seul un
  « Point d'étape » explicite se dit.
- **Remplacé par la réponse.** L'ordonnanceur de parole écarte un point d'étape non démarré dès qu'une réponse, une erreur ou une
  question est demandée après lui (`SpeechScheduler._answer_created_at`, raison `answered`) ; un point d'étape en cours de
  diction n'est pas coupé. Un point d'étape est transitoire (`SpeechKind.PROGRESS`) : une nouvelle intention le périme
  (`stale_source`) ; la personne qui parle le retient comme tout accusé.
- **Mesure.** Le banc `scripts/maestro_conversation_report.py` ne compte jamais un point d'étape réel comme accusé vide (l'échange
  `relayed` porte `progress_appends` > 0 : `LiveExchangeTrace.commentary(progress=True)`), et rapporte `progress_updates`
  (journal `progress.said`). Reste compté vide : le mot de la voix elle-même, court, après la délégation.
- **Journal** : `core.brain.symphonia.progress.said` (`seq`, `n`, `chars` ; jamais le texte).
- **Preuves** : `tests/unit/test_progress_pacing.py`, `tests/unit/test_speech_owns_voice_bridge.py` (un tour de 3 outils : ≤ 2 points
  d'étape avec contenu, aucun après la réponse ; l'ordonnanceur), `tests/unit/test_maestro_conversation_report.py`.

**Ce que la délégation reçoit (F9).** Elle n'attend aucun résultat d'outil : fire-and-forget, ouverte jusqu'à ce qu'un
commentary porte son `delegation_id`. Avec Speech propriétaire, rien n'est ajouté sur ce `delegation_id` (ni réponse du
PA, ni accusé : ils vont en contexte de séance) ; `pa_result` ne se déclenche donc pas. Le comportement du vrai
GPT-Live face à une délégation jamais « répondue » est à confirmer en recette (Slice 07).

**Journal (sans texte)** : `core.brain.symphonia.turn.speech_owned` / `turn.speech_owned_unbound`, `ack.neutral`,
`progress.said` (§ *Points d'étape réels*), (`ack.reflex_said` et `ack.suppressed` n'existent plus),
`announcement.legacy_while_bound` (prose reçue alors que Speech semble liée : dite, Symphonia fait foi).

**Preuves** : `tests/unit/test_speech_owns_voice_bridge.py` (fil, en-tête, aucun `SPEECH`, échec dit par Speech vs panne
dite par Core, accusés et suppressions, Live, observation, ordonnanceur sans chevauchement, vrai Core, preuve par le
code qu'aucun autre chemin ne porte du texte de Task).

**Éprouvé en Slice 07** (vrai Symphonia + vrai Core `python -m jarvis core`, GPT-Live simulé, racine de données jetable ;
preuves dans Symphonia `tasks/maestro-speech-owns-voice/slices/07-integration-e2e-latency/evidence/`) : tour direct
avec Speech liée = un `assistant.task.reported.v1` `direct_turn`/`speech_brain`, **aucun texte de Task sur le fil de
Live**, **rien sur le `delegation_id`** (la délégation ne reste pas suspendue côté Core : le tour se règle,
`turn.speech_owned`), un accusé réflexe (≈ 1,2 s côté Core, ≈ 1,7 à 2,9 s jusqu'au fil), un « toujours dessus » à ≈ 10 s,
puis un seul briefing ; Speech coupée = chemin d'aujourd'hui, la réponse dite une fois sur la délégation, ni accusé ni
repli ; bascule en cours de tour dans les deux sens : dite exactement une fois ; deux directs de suite : deux briefings,
dans l'ordre, une fois chacun ; bavardage : rien envoyé à Live. **Non éprouvé** : la tenue du vrai GPT-Live face à une
délégation jamais « répondue » (F9), l'audio réel, la latence avec un vrai modèle de Speech (recette Windows).

### Réponse directe : dite tout de suite (tâche `maestro-fluid-conversation`, Slice 03, F2) — [RETIRÉ en Slice 12 : G3, le PA ne parle plus à la voix]

**Décision (Human, 2026-12-15)** : pour un tour de la voix, la réponse du PA est dite **tout de suite** par la voix, avec ses
mots ; elle ne repasse plus par la publication de Speech (46 s médiane demande → réponse, dont 14 s d'attente de Speech après la
fin du PA). Speech la reçoit après coup en contexte (`answer_spoken` du compte rendu) et ne la republie pas. Remplace L4 pour
cette voie ; les accueils, annonces de fond et réveils restent à Speech.

- **Chemin** : Symphonia ne pose plus `speech_owned` sur une réponse directe terminée (elle l'écrit pour la voix). `_settle_success`
  (Speech liée, tour `REALTIME`) émet le `SPEECH` habituel avec le `work_id` `direct_answer:<corrélation>` (`supersedes_key` de
  l'emplacement du tour, inchangé). Sur GPT-Live, `live_commentary` l'encadre (`LIVE_DIRECT_FRAME` : « dis-la maintenant avec tes
  mots, l'essentiel d'abord, sans préambule ») ; la parole reste rattachée à la délégation de la séance (c'est sa réponse).
  Speech non liée, tour tapé, ancien Symphonia (drapeau `speech_owned` posé) : le chemin d'avant, octet pour octet.
- **Rien dit deux fois** : `DirectAnswerKeeper` (`jarvis/domain/direct_answers.py`) garde la réponse jusqu'à ce que le registre vocal
  la montre dite ou coupée (`SpeechObservationFeed._note_direct_answer`) ; une parole jamais commencée (`UNSPOKEN`) reste gardée.
- **Séance close** : à l'ouverture suivante, Core (`arm_direct_answer_replay`, appelé par la route du contexte de conversation)
  attend un NOUVEL abonné à `/v1/events` (Core ne rejoue rien), laisse 1,5 s à l'accueil, puis redit chaque réponse récente par
  `announce_notice` (même `work_id`, donc même cadre et même solde). **N = 10 min** (`STALE_AFTER_S`) : plus ancienne, ou déjà
  redite 2 fois sans être entendue, elle n'est plus dite mais donnée UNE fois en contexte dans le briefing d'ouverture
  (`DIRECT_ANSWERS_STALE_HEADER`). Journal : `turn.direct_answer`, `core.brain.direct_replayed`, `direct_answer.stale_as_context`.
- **Réponse longue** : le PA écrit l'essentiel et propose le reste (consigne `HOME_DIRECT_TASK_NOTE`, Symphonia) ; le détail va à l'écran.

### Migration (historique → Speech)

- Speech **non lié** : Symphonia produit la prose `delegated_mission_report`, dite telle quelle par la voie de
  compatibilité `SymphoniaPersonalAssistantBrainBackend._legacy_report_notices`
  ([docs/legacy/prose-mission-report-announcements.md](legacy/prose-mission-report-announcements.md)).
- Speech **lié** : Symphonia n'en produit plus (Slice 04) ; seules les publications arrivent.
- Un Maestro d'avant la Slice 03 rejette les publications (objet fermé) : un briefing n'est jamais lu à voix haute.

## Graphe d'architecture (Slice 06) — [construit]

Les quatre rôles sont les cerveaux du graphe en mode assistant : Speech sur `luna` (même identifiant, aucune migration),
Task sur `core`, UI sur `tool_brain`. La personne y lie un agent de Symphonia, coupe ou rallume Speech et UI, règle les
réglages déclarés du rôle et ouvre l'agent dans Symphonia ; le graphe montre l'état de chaque rôle et pulse au fil
d'activité de Symphonia. Contrat : [architecture-graph.md](architecture-graph.md) § 8 (projection, chemin Core,
pulsations, `luna`), [brain-config.md](brain-config.md) § 7 (fenêtre, écriture). Domaine :
`jarvis/domain/maestro_brain_graph.py`.

## UI Brain (Slice 05) — [construit]

Contrat : Symphonia `maestro-brains.md` § 12 et `maestro-interface.md` § 8.7 (décision H4). L'UI Brain est un agent
**complet de Symphonia** (celui que la personne lie au rôle `maestro_ui`, nœud `tool_brain` du graphe) ; Maestro lui
prête ses mains : sept **capacités d'interface** remises comme actions Maestro sur le long-poll existant.

| Pièce | Où |
| --- | --- |
| Table fermée `UI_CAPABILITIES` (nom → classe d'effet), classe `SideEffect.UI_PRESENTATION` (`ui_presentation`) | `jarvis/domain/symphonia_assistant.py` |
| Descripteurs (`UI_DESCRIPTORS`, copie de `ui_brain.UI_CAPABILITY_SPECS`, testés à l'octet contre `ui_capabilities_registration.json`) et exécuteur `MaestroUiCapabilities` | `jarvis/runtime/maestro_ui_capabilities.py` |
| Annonce et aiguillage (`attach_ui_scene`, sondée par Core après `attach_core_tools`) ; manifeste = capacités locales puis les sept capacités d'interface | `SymphoniaConnection` (`jarvis/adapters/symphonia_brain.py`), `jarvis/core/v2_app.py` |
| Lecture du rôle UI (`GET /api/maestro/brains`, `BrainsSnapshot`) et publication `runtime/maestro-ui-brain.json` | `SymphoniaConnection.refresh_brains`, `tool_brain_ownership.write_ui_brain` / `read_ui_brain` |
| Un seul propriétaire de l'écran | `tool_brain_ownership.DelegationGate`, `decide(..., ui_brain_bound=)` |

**Annonce.** Les sept capacités sont déclarées à l'enregistrement dès que Core a branché sa scène (le cas de tout Core
réel) ; sans scène, aucune. Symphonia les admet sous LEUR classe seulement, et ne les offre qu'au run de l'UI Brain.
Une scène branchée mais pas servie au moment de l'action répond `unavailable` `scene_unavailable`.

**Exécution** (correspondance détaillée : `docs/tool-brain-contracts.md` § 20). Chaque mutateur relit l'état faisant
autorité, compare `observed` (`stale_scene_epoch` : autre scène ou époque ; `stale_active_board` : autre Board actif ;
une révision plus ancienne n'est PAS un refus), passe `validate_call` du propriétaire (`unknown_object`,
`object_archived`, `unknown_surface`, `unsafe_url`, `board_archived`…), puis écrit par l'adaptateur du Tool Brain
(`SceneService.apply_if` acteur `brain`, `BoardService.switch(origin="brain")`). Résultats exactement ceux du contrat :
`ui_present` → `{outcome, object_id, surface_id, state}`, `ui_arrange` → `{outcome, object_ids, state}`, `ui_focus` →
`{outcome, target_id, state}`, `ui_surface` → `{outcome, surface_id, state}` ; `outcome` = `done` | `unchanged`
(| `scheduled` pour une bascule de Board différée par Core) ; `state` = la référence fraîche après écriture. Refus :
`error` + code du propriétaire ; `unavailable` pour `scene_unavailable` et `ui_form_unsupported` ; défaut de Jarvis :
`error` `local_capability_failed` (type journalisé). Rien n'est jamais archivé : `replaces_id` et `hide` MASQUENT.

Choix de présentation propres à Maestro (le contrat laisse la forme à l'UI Brain) :

| Forme | Écrit |
| --- | --- |
| `text` | une fenêtre (`kind window`, catégorie `note`) : `title` + `text` en résumé (≤ 2 000 caractères, borne du domaine ; au-delà `invalid_arguments` qui indique `jarvis.document`) |
| `chart`, `table`, `prefab` | une fenêtre prefab (`prefab {prefab_id, version?, data?}` ; version absente = la dernière, épinglée ; données validées par Core) ; sans `prefab`, une forme dont le catalogue n'a aucun prefab est `unavailable` `ui_form_unsupported` (V1 : pas de prefab de graphique), sinon `invalid_arguments` qui nomme le prefab à utiliser |
| `image`, `file`, `folder` | un artefact (capsule) de catégorie = la forme, chemin LOCAL absolu vérifié (`path_not_found`, `path_kind_mismatch`) en entrée de charge ; `file` suit aussi son fichier (`source_path`) ; avec `near_id`, `attach_artifact` (lien `explains`) |
| `browser` | une surface (`surface_open`, adresse publique http/https seulement) |

`near_id` pose une fenêtre à droite de son voisin (même taille, écart 24) ou y rattache un artefact ; `ui_focus`
`attention` pose un signal (`attach_signal`, id dérivé de la cible : le redemander le ranime, n'en empile pas un second).

**Un seul propriétaire de l'écran.** La connexion relit les rôles à chaque enregistrement puis toutes les 30 s au plus
(`BRAINS_REFRESH_S`, entre deux long-polls) et publie l'état du rôle UI (valide 120 s). Tant que le rôle UI est `bound` :
les outils d'écran de Jarvis qui écrivent (tous ceux à `ui_surface` sans effet `read`, création comprise) sont refusés
`ui_delegated` ; le Tool Brain local (décideur Claude CLI, mode historique `off|shadow|active`, jamais sur le chemin du
Brain) ne possède jamais l'écran (`ui_brain_bound`). Lecture des rôles en échec : journalisée
(`core.brain.symphonia.brains.read_failed` / `read_invalid`), sans effet sur la connexion ; la publication vieillit puis
ne vaut plus — l'écran revient à Jarvis (fail-safe). Core arrêté : la publication dit `shutdown`, non lié.

Journal : `core.brain.symphonia.ui.done` (capacité, issue, ids), `ui.refused` (code), `ui.failed` (défaut),
`brains.ui_role` (changement d'état du rôle). Tests : `tests/unit/test_maestro_ui_capabilities.py` (chaque capacité :
chemin heureux, `observed` périmé, refus du propriétaire, indisponible ; descripteurs = fixture),
`tests/unit/test_maestro_ui_ownership.py` (publication, refus `ui_delegated`, Tool Brain local effacé, lecture des rôles,
vrai Core servant `ui_perceive` / `ui_present`).


### La voix converse seulement (tâche `maestro-fluid-conversation`, Slice 12, G1 et G2)

**Décision (Human, 2026-12-16, en séance vocale)** : GPT-Live ne délègue jamais. Ce que dit la personne part de toute façon, tel
quel, au PA (Task Brain) et au Speech Brain ; la voix converse, et ne dit que sa propre conversation et ce que Speech publie.

- **`session.start`** (`OpenAILiveFrontend(delegation=False)`, posé quand le mode est assistant) ne déclare plus
  `"delegation": {"type": "client"}` ; une `session.delegation.created` qui arriverait quand même est ignorée (aucun évènement,
  aucun orbe violet, aucun `brain_pending`). Les modes locaux gardent la délégation, `LiveDelegationController`, le filtre
  d'acquiescements, les garde-fous `live_promise_guard` : ils ne servent plus qu'eux.
- **Prompt `maestro.live.assistant.v4.4`** (`live_prompt.py`) : la voix converse, n'a aucun outil, ne transmet rien ; pour une action
  « c'est noté, ce sera fait… » (jamais « c'est fait » sans une publication de Speech qui le dit) ; pour une information qu'elle n'a
  pas, elle dit une fois qu'elle regarde et attend Speech ; elle dit les publications (speak / verbatim / point d'étape), tient
  les notes discrètes pour du contexte, se tait pendant que la personne réfléchit.
- **Fin de tour sans VAD ni transcription finale** (`jarvis/runtime/live_utterances.py`, `LiveUtteranceSender`) : le tour se clôt
  `quiet` (**`END_OF_TURN_QUIET_S` = 1,2 s** après le dernier mot transcrit, constante unique à régler d'après `voice.live.utterance_sent.quiet_ms`),
  `voice_answered` (la voix commence à répondre, sauf la queue d'une réponse que la personne vient de couper :
  `VOICE_ANSWER_MIN_GAP_S`, lecture verrouillée), ou `session_closed`. Texte reconstruit des mots reçus (≤ 32 Kio, 4096 fragments,
  les plus anciens d'abord), un tour vide ne part jamais, les mots dits après la coupe ouvrent le tour suivant.
- **Voice → Core → Symphonia.** `LocalCoreClient.submit_utterance` → `POST /v1/conversations/<id>/utterances` (202 mis en file ; 400 / 413
  corps ; 404 `utterances_unavailable` hors mode assistant ; 503 Core qui s'arrête) → `SymphoniaPersonalAssistantBrainBackend.submit_utterance`
  → `UtteranceOutbox` (`adapters/symphonia_utterances.py` : file bornée de 32, ordonnée, un envoi à la fois, **même `utterance_id`
  rejoué** tant que Symphonia n'a pas accusé, jamais un `4xx`, session à ré-enregistrer = nouvel essai sur la nouvelle session, âge max 15 min, tout abandon = trace `error` relevée par D17)
  → `POST /api/maestro/sessions/<id>/utterances` (contrat du README de la tâche). `utterance_id` = `live:<séance>:<n>` ; Voice rejoue
  vers Core avec le même id (6 essais) ; un accroc de Symphonia ne perd rien.
- **Observations.** Dès le premier tour de parole envoyé, Core n'envoie plus les `user_heard` (Symphonia les enregistre depuis le
  tour) ; les `voice_output` continuent.
- **Parole de Speech.** Une publication sort dès que la voix et la personne se taisent : `next_notices` ne retient plus rien pour
  un « tour en vol » ; ajout `commentary` de séance (jamais un `delegation_id`).
- **Orbe.** Bleu tant que seuls les cerveaux travaillent ; la voix ne produit plus de `realtime.brain_pending`, donc plus de violet de délégation.
- **Journal** : `voice.live.utterance_sent` (`utterance_id`, `chars`, `end_reason`, `quiet_ms`, `attempts`, `outcome`, `send_ms`,
  `cut_to_accepted_ms`, `text`), `voice.live.utterance_failed`, `voice.live.utterance_truncated` ; côté Core
  `core.brain.symphonia.utterance.{queued,sent,retry,refused,dropped,replayed}`. Revue : `docs/maestro-supervision.md` (D17, D18).
- **Preuves** : `tests/unit/test_live_utterances.py`, `tests/unit/test_symphonia_utterances.py`, `tests/integration/test_maestro_duplex_delegation.py`
  (réécrit : la voix converse), `tests/unit/test_openai_live_frontend.py`, `tests/integration/test_duplex_orb_states.py`.


## Slice 13 : la voix ne coupe jamais la personne

- **Garde de parole** (`jarvis/runtime/floor_guard.py`, `FLOOR_HOLD_S` 0,9 s) : GPT-Live répond à chaque pause de 0,3-0,4 s ; une sortie dont le premier son audible tombe moins de 0,9 s après un mot transcrit de la personne est RETENUE (audio et transcript en tampon, borné à 16 s) : rejouée depuis son début quand 0,9 s passent sans nouveau mot (retard <= 0,9 s, `voice.live.floor_held` phase `release`), DIFFÉRÉE si la personne reprend pendant la retenue (phase `defer` : rien n'est joué maintenant) ; rejeu de la trace : 38 réponses sur 40 auraient été perdues par un jet immédiat, voir `docs/evidence/s13/floor-guard-replay-2026-12-17.md`, le pont coupe le haut-parleur dès un mot transcrit (deux lettres, sans candidat acoustique), et une réponse jetée ne clôt plus le tour (`voice_answered`).
- **Annonces retenues** (`HOLD_AFTER_PERSON_S` 6 s) : une parole de Speech `speak`/`verbatim` arrivée pendant que la personne parle est retenue ; la fenêtre montre « Maestro aimerait vous dire quelque chose : <sujet> » (`publication.subject`, repli : premiers mots) avec un signal sonore ; dite au clic (`POST /api/voice/hold/release`), à un « vas-y » / « je t'écoute », ou quand la personne s'est tue 6 s. Plusieurs : « Maestro a N choses à vous dire ». Le sujet part aussi à la voix en contexte discret.
- **Points d'étape** : plus jamais dits (`progress.not_spoken`). Prompt `maestro.live.assistant.v4.4`.
- **Phrases non finies** : un verrou de lecture posé par un barge-in d'avant un append coupait son second segment (`speech_truncated`) ; seule une coupure nouvelle l'arrête.
- Revue : `maestro_session_review.py` D19 (voix qui parle par-dessus), D20 (progress dit), PA du couloir d'énoncés en § 5, « requête -> premier contenu ».
- **Une réponse n'est jamais abandonnée** (règle du Human, 17/12/2026) : le texte d'une réponse différée, ou le reste non joué d'une réponse coupée par un barge-in, est gardé (`voice.live.reply_deferred`) ; la voix le reçoit AUSSITÔT (0,25 s après le dernier mot différé) en contexte discret `thinking`, donc déjà dans son contexte quand le fournisseur répond au tour fini de la personne (une note plus récente la remplace ; ce qui n'est pas parti l'est à la clôture du tour) : « Vous alliez dire : « … ». Si c'est toujours pertinent après ce que la personne vient d'ajouter, dites-le maintenant, sinon laissez tomber. » (`voice.live.reply_resumed`). Un seul « non dit » à la fois : le plus récent remplace, deux courts se joignent. Une publication de Speech coupée avant d'être entendue retourne à la retenue (`voice.speech.reheld`, notification, dite ensuite, deux fois au plus) ; une publication remplacée par une plus récente du même emplacement n'est pas redite.
- Le « Vous alliez dire » ne concerne que les réponses propres de la voix : la sortie d'une publication de Speech (premier nouvel `output_id` après un append `speak`/`verbatim`) coupée est remise en retenue par l'ordonnanceur seul, jamais doublée. Le fil Live n'a aucun indicateur « sans réponse » : l'adaptateur n'envoie que `session.thinking.append` (jamais de demande de réponse ; `test_a_thinking_ack_neither_marks_the_stream_nor_rotates_the_output`), et la règle « une note n'est pas un tour » reste au prompt ; la preuve vocale réelle reste à faire.
- **Voix impossible à couper (17/12/2026 10:15:27-10:17:28)** : trois paroles de Speech de 15 à 23 s sans un mot transcrit ni un candidat de barge-in. Cause : à 10:14:59 un candidat à +21 dB de marge est récusé `barge_in_output_finished` avec `learned: true` (`voiced_ms` 0) ; `NearEndDetector.release(learn=True)` relevait alors le couplage à `excès - 10 + 2` = environ +14 dB, plancher qui ne redescend qu'à 0,2 dB par seconde de parole : détecteur sourd, garde d'écho fermée, le fournisseur n'entend plus le micro, donc aucun transcript. Correctifs : rien n'est appris sur `barge_in_output_finished`, et le relèvement est borné à `initial_coupling_db + 6 dB` (`LEARN_CEILING_ABOVE_INITIAL_DB`). Les tests de `test_barge_in_sustain.py` / `test_barge_in_decider.py` le gardent.
- **Coupure sur la vraie voix seulement, reprise après un faux départ** (retour du Human, 17/12/2026 10:47) : une transcription fantôme (« doute », 10:47:21, aucune voix proche) coupait la voix. Un mot transcrit ne coupe plus seul : il faut le candidat acoustique (voix proche entendue, volume baissé), puis deux mots ou dix lettres (fenêtre de 2,5 s, les transcripts retardent d'environ 1,4 s) ; sinon le volume revient. L'audio de la sortie coupée est gardé (60 s, 3 sorties) : si le tour qui suit est vide, un bruit, ou un « non rien / t'inquiète / continue / j'ai rien dit » (`is_carry_on`), ou si aucun mot n'arrive 2,5 s après la coupure, la voix reprend là où elle en était sous un nouvel identifiant de sortie (`voice.live.reply_replayed`), la réponse du fournisseur à ce tour vide (« ah ok ») est écartée. Un tour avec du contenu : pas de reprise, note « Vous alliez dire ».
- **Boucle de notes** (trace 10:49:24-31) : la note `thinking` « Vous alliez dire » déclenche une réponse du fournisseur (nouvelle sortie 25-110 ms après chaque note), qui devenait un nouveau « non dit », donc une nouvelle note. La note ne part plus pendant que la personne parle : une fois, à la clôture de son tour ; jamais deux fois le même texte ; la sortie qui commence dans les 3 s après une note est sa réponse et ne devient pas un « non dit ».

## Slice 16 : la réponse au tour suivant se joue, rien n'est dit sans être joué
- Le verrou de lecture d'un barge-in ne couvre que la QUEUE de la sortie coupée (sorties connues au verrou) : une sortie nouvelle, après que la personne a reparlé, est la réponse à son tour suivant et se joue (trace 10:47-10:54 : « Oui, je suis là » généré puis jeté, voix muette jusqu'à ARRÊTER). Compatible avec la reprise « non rien » (qui lève elle-même le verrou).
- Sur une séance à garde de parole, `voice_output` (Core / Symphonia) et `heard_chars` de l'échange ne portent que ce qui est JOUÉ ; une réponse différée, jetée ou en queue verrouillée n'est pas rapportée comme dite. Détecteur D21 de la revue : « réponse générée, jamais entendue » (`heard: false`).
- Les sorties de quelques lettres (« Maestro ? », « De ») produites sur une reprise de parole ne sont ni un « non dit » ni un échange.
- Prompt v4.2 : jamais d'action annoncée comme faite ou en cours (« j'ouvre la carte »).

## S16b : arrêt propre, redémarrage, répétitions
- **Crash à ARRÊTER (16:45:34, `VoiceFrontend events are single-consumer`, Voix morte code 2)** : le lecteur interne de la garde de parole (`_events_with_floor`) n'était pas fermé quand le pont abandonnait `events()` ; sa lecture du fournisseur restait en vol, `_reading` retombait à faux et `_close` relisait `frontend.events()`. Un seul lecteur pendant toute la vie de la séance : `events()` ferme le générateur interne (`aclose`) avant de se dire fini, le nettoyage est protégé (`shield`) et attendu par `_close` (`_reader_cleanup`) ; la relecture de fin ne fait plus tomber l'arrêt (`voice.live.drain_skipped`).
- **Voix relancée « sans contrôle de sortie » (16:46:18, arch `legacy`, NoneType)** : pas une pile ni une architecture mal relancée (la Voix est revenue en Duplex GPT-Live). Un second ARRÊTER est arrivé PENDANT l'ouverture automatique : il a fermé la séance (`_session = None`) entre sa création et `attach_core`, et le contrôle « pile sans contrôle de sortie » a levé un `ConfigurationError` trompeur. L'ouverture est maintenant annulée proprement (`voice.activation_cancelled_by_stop`), sans alerte.
- **Répétitions** : le plafond de remises en retenue suit l'annonce d'origine (une remise au plus) et non chaque demande recréée ; un tour de rejet / d'accord (« c'est bon », « j'ai compris », « arrête », « laisse tomber », « ta gueule », « on s'en fout », « ok ok ») annule les annonces retenues ou remises en retenue (`voice.speech.hold_cancelled_by_person`) et le « non dit » ; la note « Vous alliez dire » ne porte jamais un contenu déjà entendu.
- **Clôture d'un sujet par Speech (Symphonia Slice 18, S16c)** : une publication dont `supersedes` nomme des SPEAK déjà remis à Voice retire aussi ce qui les attend encore côté Voice (en file, retenu, remis en retenue), pas seulement la même case : la boîte note les emplacements de parole des candidats remplacés (`BridgeItem.withdraw_slots`), le contexte discret les porte (`refs.withdraw_slots`, Core -> `brain.context.requested`) et l'ordonnanceur les retire (`voice.speech.withdrawn_by_speech`, jamais redits, jamais remis en retenue). La voix reçoit la note « N'en reparlez plus » en contexte discret comme toute publication silencieuse. Une parole déjà en cours n'est pas coupée. Un SPEAK qui en remplace d'autres ne retire que l'emplacement hérité (inchangé).

## S16d : pas de remplissage nu, contexte de départ = Speech seul
- **Prompt v4.3** : jamais un remplissage nu (« je regarde », « j'y pense ») comme tour entier ; réponse sur le fond avec le contexte et la conversation ; quand un fait manque, dire franchement ce que l'on sait, que la suite viendra, et garder la conversation vivante ; une action reçoit UNE confirmation courte qui la nomme (« Très bien, j'affiche le board. »), jamais « c'est fait » ; jamais un état de l'application non donné par le contexte (« la demande de contrôle d'écran attend dans le dock », 17:54:01). Détecteur D22 de la revue (reflex <= 15 caractères sans réponse relayée sous 20 s).
- **Contexte initial d'une séance Maestro** (`session.start`, `initial_context`) : avant, le briefing de Speech PLUS les 8 derniers tours de la conversation PARTAGÉE (même `conversation_id` d'une séance à l'autre : les échanges des séances d'avant rejoués à chaque ouverture, d'où la boucle sur « la branche Jarvis ») PLUS le contexte de travail d'une bascule ; maintenant (`selected_voice_context(..., speech_only=True)`, G4) : le briefing de Speech seul. Le briefing permanent ne redemande plus d'annoncer un candidat déjà dit (« déjà dit à la personne : ne le redites pas »).
- **Vue de debug et fidélité (S16d, audit mémoire)** : `voice.initial_context.served` (texte borné de chaque message du contexte initial + empreinte `hash`, aussi `initial_context_hash` / `initial_context` dans `voice.live.session_config`) ; le texte relayé de chaque briefing et SPEAK (<= 400 car.) dans `speech.received` / `speech.relayed` et `voice.speech.briefing_appended`. Revue : D22 remplissage nu, D23 répétition d'un sujet dans une séance, D24 contexte périmé ou massif à l'ouverture (tours d'avant rejoués, inondation de re-brief), D25 sorties vocales rapportées seulement à la fermeture ; `--audit-memory` (tailles et plus vieil élément des magasins Speech de Symphonia, contextes servis par Jarvis).
- **Observations à Speech** : une parole de publication finie (conclusion de l'ordonnanceur) envoie aussitôt au registre de Core le texte réellement joué, `confirmed` + `COMPLETE`, avec l'annonce dite (`note_speech_finished`) ; avant, Speech ne voyait que des queues d'un mot puis un lot `estimated` à la fermeture (17:52:55). Un énoncé de 15 caractères ou moins (de la voix hors publication, ou de la personne) n'est jamais une observation. Une parole de Speech déjà commencée et remplacée par une plus récente du même emplacement est COUPÉE (`voice.speech.superseded_cut`), jamais finie ni remise en retenue.

## S16e : prompt v4.4, pas de ressassement
- Un « Je regarde ça. » / « Je vais voir ça. » est permis UNE fois quand le contexte n'a vraiment pas le fait (la réponse de Speech est dite à son arrivée, jamais une impasse) ; pas quand le contexte l'a. Aucune garde déterministe (le Human : « ça ne me dérange pas »). D22 de la revue : un remplissage (<= 25 car.) suivi d'une réponse relayée sous 30 s n'est pas signalé ; les queues d'une réponse coupée non plus. Sur la trace 20:11-20:21 : 0 signalement (les « Je regarde ça pour vous » de 20:17 et 20:20 sont suivis d'une réponse).
- Jamais « je ne peux pas… » sur une capacité de l'application ou de l'équipe (20:13:01, faux : `home.window.control`) : c'est noté, je regarde, le résultat publié dit ce qui est possible. Jamais « Au fait, je confirme… » spontané : une chose déjà dite ne revient que si la personne le demande.
- Re-voix : 20:17:33 et 20:18:11, la même annonce « Réunion Vatinel » publiée sous deux candidats (`:22`, `:26`), dite deux fois, puis une troisième fois par le modèle de lui-même (20:19:47, aucune source côté Jarvis : ni `reply_resumed` (un seul, 13 caractères), ni remise en retenue). La boîte ne remet plus sous un autre candidat un contenu déjà entendu en entier (10 min, `already_spoken`).
