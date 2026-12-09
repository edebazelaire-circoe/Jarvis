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
    `task_reports_not_subscribed`, `ui_requests_not_subscribed`, `maestro_session_absent`,
    `maestro_ui_capabilities_missing`) et des clés de réglages par rôle (`ROLE_SETTING_KEYS` : Speech
    `rebrief_max_items`, UI `max_mutations_per_run`, `preferred_forms` ; nommées, jamais revalidées ici) ;
  - `VoiceObservation` + `observations_request` : ce que Voice a réellement dit ou entendu (`confirmed` /
    `estimated`), à envoyer par `POST /api/maestro/sessions/<id>/observations` (route bâtie par la Slice 02).
- `tests/fixtures/maestro_brains/` — copies conformes des fixtures Symphonia ; `tests/unit/test_maestro_brains_wire.py`.

## Compatibilité

`symphonia_assistant.Announcement` est un objet fermé : une annonce qui porte `publication` y est **refusée**
(`rejected_announcements`), jamais dite. Un Maestro qui ne connaît pas encore les publications ne lit donc jamais à voix
haute un briefing silencieux. Les annonces `delegated_mission_report` sont inchangées.

## Ce qui n'est pas encore branché

Le pont vers Live (quiet context / parole) et l'envoi des observations viennent avec la Slice 03. Le graphe et la
fenêtre du cerveau (Slice 06) sont construits : section suivante.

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
