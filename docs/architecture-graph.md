# Graphe d'architecture : contrat runtime

Le graphe d'architecture est la vue **opérationnelle** des cerveaux de JARVIS et de leurs liaisons audio et
système : Réglages › Architecture & Agents › onglet Architecture. Ce n'est pas un schéma décoratif : chaque
liaison basculable correspond à un réglage runtime réel, et la basculer change le chemin d'appel réel.

Règle produit : **le graphe décide de ce qui peut parler à quoi ; un cerveau décide quand il délègue ; la
configuration globale des sous-agents décide quel agent ou modèle exécute un rôle délégué.**

## 1. Modules

| Module | Rôle |
| --- | --- |
| `jarvis/domain/architecture_graph.py` | Types purs (nœud, port, liaison, snapshot, disposition), compatibilité des ports, codes d'erreur stables |
| `jarvis/runtime/architecture_graph.py` | Projection du runtime vivant, service de mutation transactionnelle, `FileSettingsStore`, observations |
| `jarvis/runtime/architecture_layout.py` | Store de disposition (positions), séparé de la topologie |
| `jarvis/runtime/architecture_graph_routes.py` | Routes aiohttp `ArchitectureGraphRoutes.routes()`, montées par le Control Center (`_install_architecture_services`, Slice 07) sur un service unique |
| `tests/fixtures/architecture_snapshot_{duplex,simple}.json` | Fixtures de l'interface, produites par la projection (`JARVIS_WRITE_ARCHITECTURE_FIXTURES=1 pytest tests/unit/test_architecture_graph.py`) |

Le graphe n'a **pas d'état propre**. Il projette des réglages qui existent ailleurs (`binding`) et observe ce qui
tourne d'après les publications des processus :

- battement `<runtime>/.voice_runtime` de Voice (identité de configuration chargée, frais = moins de 5 s) ;
- publication `<runtime>/tool-brain-ownership.json` du Tool Brain (mode vivant, propriété de l'écran) ;
- jeton `<runtime>/core.token` (Core démarré).

## 2. Forme JSON (`GET /api/architecture`)

Le snapshot lui-même, sans enveloppe. `schema_version: 1`. Champs fixés par le contrat de la tâche
(`tasks/jarvis-architecture-agents-settings-editor/docs/11-graph-wire-contract.md`) ; les ajouts sont marqués *ajout*.

- `revision` : `t-<empreinte>`, **calculée** à partir des réglages persistés qui portent la topologie
  (`voice_architecture`, `voice_arch`, `voice_stack`, `voice_surface`, `tool_brain`) et des variables
  `JARVIS_TOOL_BRAIN`, `JARVIS_VOICE_ARCH`, `JARVIS_VOICE_STACK`. Toute écriture d'un de ces réglages, par le
  graphe ou par une autre page, la périme. L'état vivant n'y entre pas : un battement manqué ne refuse pas une
  écriture.
- `voice_architecture` : `{id, label, settings_target: "architecture_compat", source}` (*ajout* : `source` =
  `settings` | `env` | `default`). `id` ∈ `simple`, `front_brain`, `duplex`, `legacy`, `continuous_brain`,
  `unknown`. Le choix de l'architecture reste dans Avancé ; le graphe l'affiche en lecture seule.
- `nodes[]` : `id`, `kind` (`brain` | `endpoint` | `pool`), `label`, `brain_type` ou `endpoint_type`,
  `process`, `system`, `state` (`active` | `inactive` | `shadow` | `unavailable`), `state_reason`,
  `activation {mutable, reason}`, `configurable`, `ports[]`, *ajout* `details` (lecture seule, propre au nœud).
- `ports[]` : `id`, `direction` (`in` | `out`), `channel`, `family`. Deux ports se relient seulement d'une
  sortie vers une entrée, de même canal et de même famille (`port_incompatibility`).
- `connections[]` : `id` (`<nœud>.<port>-><nœud>.<port>`), `source`, `target`, `channel` (`audio` | `request` |
  `response` | `tool_call` | `event` | `speech`), `purpose`, `enabled`, `mutability`, `locked_reason`,
  `impact_when_disabled`, `applies`, `pending`, `governed_by`, `binding`.

### Nœuds réels par architecture

Seuls les nœuds qui existent dans l'architecture vocale effective sont projetés. Aucun cerveau spéculatif.

| Nœud | `id` | Présent |
| --- | --- | --- |
| Micro (entrée audio) | `mic` | toujours |
| Surface vocale (Realtime, GPT-Live ou Gemini Live) | `voice` | toujours |
| Front Brain « Luna » | `luna` | `front_brain` seulement |
| Core Brain (BrainOrchestrator, CLI cerveau, Back Brain worker) | `core` | toujours |
| Tool Brain | `tool_brain` | toujours, `inactive` quand il est coupé |
| Sous-agents (pool CLI, outil `Agent`) | `subagents` | toujours |
| Haut-parleurs (sortie audio) | `speakers` | toujours |

Les identifiants de nœud sont stables ; la configuration des cerveaux les réutilise ([brain-config.md](brain-config.md)).

## 3. Liaisons et mutabilité

| Liaison | Canal | Mutabilité | `binding` | `applies` |
| --- | --- | --- | --- | --- |
| `mic.audio_out->voice.audio_in` | audio | `required_locked` | `fixed:voice.capture` | `voice_restart` |
| `voice.audio_out->speakers.audio_in` | audio | `required_locked` | `fixed:voice.playback` | `voice_restart` |
| `voice.delegate->core.request` (Duplex) | request | `toggleable` | `voice_architecture.config.brain_orchestration` | `voice_restart` |
| `voice.delegate->core.job` (Simple, Front Brain) | tool_call | `toggleable` | `voice_surface.back_brain_delegation` | `voice_restart` |
| `voice.delegate->core.request` (cerveau continu) | request | `required_locked` | `voice_architecture` | `voice_restart` |
| `voice.delegate->core.job` (legacy, `claude_task`) | tool_call | `required_locked` | `voice_architecture` | `voice_restart` |
| `voice.transcripts->luna.transcripts`, `luna.hints->voice.hints` | event | `required_locked` | `voice_architecture` | `voice_restart` |
| `core.speech->voice.speech_in` | speech | `required_locked` | `fixed:brain.speech.requested` | `live` |
| `core.events->tool_brain.wake` | event | `toggleable`, `required_locked` si `JARVIS_TOOL_BRAIN` est posée | `tool_brain.mode` | `core_restart` |
| `core.agents->subagents.spawn` | tool_call | `governed` | `brain_config.core.delegation` | `null` |

`binding` préfixé `fixed:` : chemin du code sans interrupteur. Une liaison `required_locked` porte toujours son
`locked_reason`.

- **Duplex** : désactivée, la délégation Live retombe sur l'analyse spéculative de Core, sans outils ni
  sous-agents (`live_delegation.py`).
- **Simple / Front Brain** : nouveau réglage `voice_surface.back_brain_delegation` (bloc de
  `control-center-settings.json`, absent = `true`). À `false`, `RealtimeFrontendSession.connect` retire
  `back_brain_delegate` du catalogue de la session, ne construit pas le contrôleur de délégation (un appel
  halluciné répond `unavailable`, raison `back_brain_delegation_disabled`) et ajoute la consigne `VOICE_ALONE_RULE` (déclarée dans les preuves de prompt,
  `voice.back_brain_delegation.disabled.v1`) : la voix traite seule. Le réglage entre dans l'identité de
  configuration de Voice (`VoiceComposition.configuration_id`, seulement quand il est coupé).
- **Tool Brain** : nouveau réglage persistant `tool_brain.mode` (`off` | `shadow` | `active`), lu par
  `tool_brain_wiring.resolve_mode` au démarrage de Core. `JARVIS_TOOL_BRAIN` posée (non vide) garde la priorité et
  verrouille la liaison avec la raison « imposé par l'environnement ». Activer la liaison écrit `shadow`, ou
  `active` si c'était la valeur persistée ; la désactiver écrit `off`.
- **Sous-agents** : lecture seule sur le graphe, `governed_by = {"kind": "brain_config", "node": "core",
  "field": "delegation"}`. Son seul écrivain est le champ de délégation de la configuration du cerveau
  (`<runtime>/brain-config.json`, [brain-config.md](brain-config.md) § 3) ; `applies` est alors celui de ce champ.
  `enabled = delegation != never` : `never` retire l'outil `Agent` au lancement du CLI cerveau et le hook refuse
  l'appel du cerveau dès l'appel suivant. La tendance n'entre dans la révision de topologie que hors du défaut
  `standard`.
- **Mode du Tool Brain** (`off` | `shadow` | `active`) : réglage du nœud, écrit par
  `ArchitectureGraphService.set_tool_brain_mode` (fenêtre du cerveau), même bloc `tool_brain.mode` et même
  révision que la liaison.

## 4. Écritures

| Route | Corps |
| --- | --- |
| `POST /api/architecture/connections/{id}` | `{"base_revision", "enabled"}` |
| `POST /api/architecture/connections` | `{"base_revision", "source": {node, port}, "target": {node, port}, "channel"}` |
| `DELETE /api/architecture/connections/{id}?base_revision=` | - |

Succès : `200 {"ok": true, "changed": bool, "snapshot": {…}}`. Refus : `{"ok": false, "code", "reason",
"snapshot"}`, `reason` en français.

| Code | Statut | Quand |
| --- | --- | --- |
| `architecture_revision_stale` | 409 | `base_revision` différente de la révision courante |
| `connection_locked` | 423 | liaison `required_locked` |
| `connection_governed` | 422 | liaison `governed` : se règle dans la fenêtre du cerveau |
| `connection_unknown` | 422 | liaison ou nœud absent de l'architecture courante |
| `connection_incompatible` | 422 | ports de sens, canal ou famille incompatibles |
| `connection_unbindable` | 422 | *ajout* : ports compatibles mais aucun mécanisme du runtime ne porte la liaison |
| `connection_not_removable` | 422 | *ajout* : suppression d'une liaison basculable (la désactiver) |
| `architecture_request_invalid` | 400 | *ajout* : corps illisible ou champ mal typé |
| `architecture_apply_failed` | 500 | configuration cible refusée, écriture impossible, ou bascule de Voice impossible |
| `architecture_snapshot_failed` | 500 | *ajout* : lecture du snapshot impossible (`GET`) |

Aucune liaison `creatable_removable` n'existe dans le runtime actuel : création et suppression sont refusées avec
une raison. La valeur reste au contrat pour un futur cerveau.

**Transaction.** Sous un verrou du processus : relecture des réglages, révision, mutabilité ; calcul des
réglages cibles et validation complète (projection cohérente, composition vocale cible démarrable) **avant**
toute écriture ; écriture atomique (temporaire puis remplacement) ; pour une liaison vocale, demande de bascule
de Voice (`voice_switch`, même règle que `POST /api/settings`). Si la bascule ne peut pas être demandée, les
réglages précédents sont réécrits et la réponse est `500 architecture_apply_failed`. Écrire la valeur déjà en
place est un succès sans écriture (`changed: false`). Le retour porte toujours le snapshot relu après coup.

Journal (`RuntimeJournal`) : `architecture.connection.updated` | `unchanged` | `rejected` | `write_failed` |
`rolled_back` | `rollback_failed`, `architecture.write.refused`, `voice.switch.requested`.

## 5. Application différée (`applies`, `pending`)

- `live` : effet immédiat (aucune liaison basculable ne l'est aujourd'hui).
- `next_turn` : relu au tour suivant (réservé ; aucune liaison actuelle).
- `voice_restart` (*ajout*) : relu au démarrage de Voice. L'écriture demande la bascule de Voice, qui ferme la
  surface au point sûr et la relance sur la nouvelle configuration, la conversation continuant.
- `core_restart` : relu au démarrage de Core (Tool Brain). L'écriture est acceptée et persistée ; elle vaut au
  prochain démarrage de Core. Aucun agent ne redémarre JARVIS (CLAUDE.md).

`enabled` est l'état du runtime **vivant** ; `pending = {"enabled", "applies"}` signale une valeur persistée qui
attend son redémarrage :

- Voice : si l'identité publiée par Voice diffère de celle des réglages et que la valeur opposée de **cette**
  liaison l'explique, `enabled` = ancienne valeur, `pending` = nouvelle. Voice arrêté ou écart dû à un autre
  réglage : valeur persistée, sans `pending`.
- Tool Brain : mode vivant = mode publié s'il est frais, `off` sans publication fraîche (un Tool Brain coupé ne
  publie rien) ; inconnu si Core est arrêté ou la publication illisible (valeur persistée, sans `pending`).

## 6. Disposition (interface seule)

`GET /api/architecture/layout` → `{"ok", "schema_version", "revision": "l-<n>", "positions": {nœud: {x, y}}}` ;
`PUT` avec `{"base_revision", "positions"}`. Fichier `<runtime>/architecture-layout.json`, révision compteur
propre, `409 layout_revision_stale`, `400 layout_invalid` (coordonnées finies, bornées), `500
layout_write_failed`. Aucun module du runtime ne le lit et il n'entre pas dans la révision de la topologie.
Une disposition illisible est signalée (`architecture.layout.unreadable`) puis traitée comme vide.

« Recentrer » (`fitView`, aussi à l'ouverture tant que la vue n'a pas été réglée à la main) cadre le graphe dans la
partie du canevas que ni la barre d'outils (haut) ni la barre de zoom (bas) ne recouvrent (`overlayBands`, mesurées) :
un nom de nœud n'est jamais posé sous « Relire » (à 68 %, le haut de « Speech Brain » y passait -- maestro-brains-v1
Slice 07). Les noms se replient, jamais tronqués.

## 7. Limites connues

- L'environnement consulté pour « imposé par l'environnement » et pour l'architecture vocale est celui du
  processus du Control Center, qui héberge le service ; Core et Voice sont lancés avec le même `.env`.
- Le verrou (`write_lock`) sérialise les écritures du graphe et celles de la configuration des cerveaux
  ([brain-config.md](brain-config.md), qui réutilise `write_settings` pour l'écriture et la bascule de Voice) ;
  une écriture concurrente de `/api/settings` est détectée par la révision calculée, pas empêchée.
- La règle de bascule de Voice est unique depuis la Slice 07 : `voice_switch.plan_voice_switch`, appelée par
  `request_voice_switch` (ce service) et par `ControlCenter.save_settings`
  ([settings/architecture-agents.md](settings/architecture-agents.md) § 4).

## 8. Mode assistant Symphonia : les cerveaux de Symphonia sur le graphe (maestro-brains-v1, Slice 06)

En mode assistant (`JARVIS_ASSISTANT_MODE=symphonia`, [symphonia-assistant-mode.md](symphonia-assistant-mode.md)), les
cerveaux du graphe sont les **rôles de Symphonia** (contrat Symphonia `docs/concepts/maestro-brains.md`, décision H3) :

| Nœud | Libellé | Rôle Symphonia | Ce que le nœud montre |
| --- | --- | --- | --- |
| `voice` | Voice Brain | `voice` (`client_owned`) | la surface vocale de Maestro, inchangée |
| `luna` | Speech Brain | `speech` (`maestro_speech`) | **Speech prend la place de Luna** : même identifiant (voir § 8.4) |
| `core` | Task Brain · PA | `task` (`personal_assistant`) | le PA, joignable par Core |
| `tool_brain` | UI Brain | `ui` (`maestro_ui`) | l'agent qui décide de l'écran ; le Tool Brain local historique reste dans `details` et la fenêtre |

Le mode local garde le graphe d'avant (aucun `brain_role`, mêmes nœuds, même révision).

### 8.1 Projection et état

`project_architecture(..., assistant=)` (lu par le résolveur unique) ajoute les ports et les liaisons que les rôles
portent. Celles d'un rôle sont **gouvernées** par la fenêtre du cerveau (`governed_by = {"kind": "brain_config",
"node", "field": "role_enabled"}`), allumées quand le rôle tourne (`bound`, lecture de Symphonia) ; celles du pont
Voice / Speech (Slice 03, `jarvis/domain/speech_bridge.py`) ne sont projetées que si ce pont est dans ce Maestro
(`maestro_brain_graph.speech_bridge_built`, sonde du module) — sans lui Maestro refuse les publications et n'envoie
aucune observation :

| Liaison | But | Mutabilité, `binding` | Dessinée quand |
| --- | --- | --- | --- |
| `core.reports->luna.reports` | « comptes rendus » : fin de tour, avancement, tour direct du PA (`assistant.task.reported.v1`) | gouvernée, `symphonia:maestro_speech` | Speech `bound` |
| `luna.queries->core.queries` | « interrogation · réponse » : Speech interroge le PA (`speech.ask_task`), la réponse revient par la même arête | gouvernée, `symphonia:maestro_speech` | Speech `bound` |
| `luna.speech->voice.speech_in` (pont) | « briefing · parole » : le contexte discret ET la parole de Speech, vers Voice. C'est UNE arête de Speech ; le relais par Core (long-poll, `brain.context.requested`, `brain.speech.requested`) est un détail d'implémentation, jamais une arête de Task | gouvernée, `symphonia:maestro_speech` | Speech `bound` |
| `voice.observations->luna.observations` (pont) | « observations » : ce que Voice a dit et entendu (`POST …/observations`) | gouvernée, `fixed:maestro.observations` | Speech `bound` |
| `core.ui_requests->tool_brain.requests` | « affichage » : demandes d'affichage du PA (`maestro.ui.requested.v1`) | gouvernée, `symphonia:maestro_ui` | toujours (allumée si UI `bound`) |
| `core.speech->voice.speech_in` | « repli · parole directe » : la parole historique du PA, annonces dites telles quelles (`legacy_announcements`) | gouvernée (par Speech), `fixed:brain.speech.requested`, drapeau `fallback` | Speech **non** `bound` (ou sans pont) seulement |

**Une arête existe ssi son chemin existe dans l'état.** Speech `bound` : les quatre arêtes de Speech sont dessinées et
**aucune arête Task → Voice** ne l'est (`core.speech->voice.speech_in` est retirée par `overlay_brains`). Speech
`unbound`, `disabled` ou `unavailable` : aucune arête de Speech ; la parole historique de Task vers Voice est dessinée,
seule, **en repli** (tirets longs, italique, libellé « repli · parole directe »), allumée seulement si l'état est lu
(rôles illisibles : coupée). Mêmes états que la fixture partagée `maestro_graph_states.json` (`validate_graph_state`),
vérifiée par `test_the_drawn_edges_are_the_ones_of_the_shared_graph_state_fixture`. Sans le pont, Speech ne joint pas
Voice : le repli reste dessiné. Le mode local garde son arête verrouillée `core.speech->voice.speech_in` inchangée.

`overlay_brains` pose aussi sur chaque arête de rôle son mot court (`label`, `LINK_LABELS`) ; la page l'affiche à la
place du nom du canal.

Le nœud Speech montre sa **dernière décision** et la durée de son **dernier saut** (T3 → T5 des marques de sa dernière
activité, sinon la durée de l'étape ; `speech_activity_words`), et le nombre de **replis de délai** vus par la page
(`reason_code: speech_deadline`) ; le nœud Task dit « Rend compte à Speech. » (jamais « parle »), ou « Parle
directement à la voix (repli) » quand Speech ne tourne pas.

Le pool `subagents` y est **inactif** et sa liaison `core.agents->subagents.spawn` coupée
(`SUBAGENTS_ASSISTANT_REASON`) : le cerveau CLI local n'est pas démarré en mode assistant, rien ne lance ces
sous-agents ; le PA délègue par ses missions dans Symphonia (Slice 07 : plus de second chemin d'exécution dessiné).

La liaison Duplex `voice.delegate->core.request` y est `required_locked` (`fixed:assistant_containment.duplex`) : la
composition contenue délègue toujours au PA, le réglage enregistré n'est ni lu ni un interrupteur (avant la Slice 06,
une installation sans `voice_architecture` enregistrée faisait échouer `GET /api/architecture` en mode assistant).

La projection ne sait rien de Symphonia : `GET /api/architecture` relit les rôles **par Core** à chaque réponse
(`ArchitectureGraphRoutes._payload` → `MaestroBrainsClient.read`, 6 s au plus) et les pose sur les nœuds
(`jarvis/domain/maestro_brain_graph.overlay_brains`) : `bound` → actif, `unbound` / `disabled` → inactif, `unavailable`
→ indisponible, la raison du serveur en clair (`DEGRADED_WORDS`) suivie de ce qui se passe à la place
(`FALLBACK_WORDS`). Task garde le pire de Core (arrêté) et du rôle. Chaque nœud de rôle reçoit `details.brain` (le rôle
tel que servi, ses mots, `editor_url`) ; le snapshot reçoit `maestro_brains = {status, code?, reason?,
symphonia_origin}`. Rôles illisibles (Core ou Symphonia injoignable, réponse hors contrat) : chaque nœud de rôle est
indisponible avec la phrase, liaisons de rôle coupées, avis au-dessus du graphe — jamais un état supposé.

### 8.2 Le chemin des lectures et écritures

Seul Core tient le cookie de Symphonia. Le Control Center passe donc par Core :

| Couche | Fichier | Routes |
| --- | --- | --- |
| Core → Symphonia | `jarvis/adapters/symphonia_brain_roles.py` (`SymphoniaBrainRoles`, sur `SymphoniaConnection.call`) | `GET /api/maestro/brains`, `PUT /api/maestro/brains/<role>`, `GET /api/maestro/brains/activity` |
| Control Center → Core | `jarvis/protocol/maestro_brain_routes.py`, `LocalCoreClient.maestro_brains*` | `GET /v1/maestro/brains`, `PUT /v1/maestro/brains/{role}`, `GET /v1/maestro/brains/activity` |
| Page → Control Center | `jarvis/runtime/maestro_brains_http.py` (`MaestroBrainsClient`, `MaestroBrainsRoutes`) | `GET /api/maestro/brains`, `GET /api/maestro/brains/activity` ; écriture par la fenêtre du cerveau ([brain-config.md](brain-config.md) § 7) |

Après une écriture, Core relit les rôles (`refresh_brains`) : la publication du rôle UI (propriétaire de l'écran,
`maestro-ui-brain.json`) suit aussitôt. Refus : le code de Symphonia, son statut (`brain_agent_not_found` 404…) et
**sa phrase** (`SymphoniaCallError.message`, une ligne, 400 caractères au plus ; la table locale `refusal_words`
seulement quand Symphonia n'en donne pas -- Slice 07) ;
`maestro_brains_local_mode` 409, `maestro_brains_not_connected` 503 (lien de connexion en attente),
`maestro_brains_unreachable` 503/504, `maestro_brains_invalid` 502, `maestro_brains_core_unreachable` 503 (Control
Center → Core), `maestro_brain_activity_unsupported` 501 (Symphonia sans le fil). Journal :
`core.brain.symphonia.brains.graph_updated|graph_update_refused|graph_read_invalid|activity_unavailable|activity_recovered`,
`architecture.brains.unavailable|recovered`, `ui.maestro_brains.core_unreachable`.

### 8.3 Activité : halo et pulsations

La page sonde `GET /api/maestro/brains/activity?after=` (3 s ; 15 s après un échec, 60 s si Symphonia ne sert pas le
fil ; en pause quand la page est cachée), relais du fil de Symphonia (`maestro-brains.md` § 6.1). Chaque étape arrive
avec `targets = {node, connections, tone}` calculé côté serveur (`activity_targets`) : un compte rendu du PA (`reported_*`)
traverse `core.reports->luna.reports`, un réveil de Speech par un événement la même ; une interrogation (`ask_task`)
`luna.queries->core.queries` ; `published_silent_context` et `published_speak` traversent `luna.speech->voice.speech_in`
(jamais le relais par Core) ; le repli du délai du chemin chaud (`noop`, `reason_code: speech_deadline`) pulse cette même
arête d'un ton distinct, `warn` ; l'accusé de réflexe de Voice ne pulse rien (il est à Voice) ; un réveil de l'UI Brain
`core.ui_requests->tool_brain.requests` ; un réveil par observation `voice.observations->luna.observations` ;
`failed` → ton `bad`, `noop` → ton calme. La page fait pulser ce
nœud et ces liaisons (1,8 s ; contour fixe sous `prefers-reduced-motion`), annonce la dernière étape (`aria-live`), la
liste dans le panneau État (« Activité des cerveaux »), puis relit le graphe sans indicateur (l'état a pu changer). La
première lecture (et un fil remis à zéro, `reset`) s'affiche sans pulser : ce n'est pas « maintenant ». Aucune
pulsation n'est inventée par la page.

### 8.4 `luna` : pas de migration

Speech **prend l'identifiant** `luna` (le fil de Symphonia dit `maestro_brain_id: "luna"` pour Speech depuis la Slice
01). Conséquence voulue : les positions enregistrées (`architecture-layout.json`), les fichiers d'architecture
(« Gestion »), `brain-config.json` (qui ne porte que `core`) et les fixtures restent valables tels quels ; aucune
écriture de migration n'existe ni n'est nécessaire. En mode local Front Brain, `luna` reste Luna ; en mode assistant,
Front Brain n'est jamais composé ([symphonia-assistant-mode.md](symphonia-assistant-mode.md) § 3), donc les deux sens ne
coexistent jamais. Un fichier d'architecture exporté dans un mode et chargé dans l'autre applique ce que le graphe
courant permet et compte le reste « ignoré » (règle de « Gestion », § 6).
