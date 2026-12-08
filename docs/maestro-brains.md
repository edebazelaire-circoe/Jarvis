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
  - `VoiceObservation` + `observations_request` : ce que Voice a réellement dit ou entendu (`confirmed` /
    `estimated`), à envoyer par `POST /api/maestro/sessions/<id>/observations` (route bâtie par la Slice 02).
- `tests/fixtures/maestro_brains/` — copies conformes des fixtures Symphonia ; `tests/unit/test_maestro_brains_wire.py`.

## Compatibilité

`symphonia_assistant.Announcement` est un objet fermé : une annonce qui porte `publication` y est **refusée**
(`rejected_announcements`), jamais dite. Un Maestro qui ne connaît pas encore les publications ne lit donc jamais à voix
haute un briefing silencieux. Les annonces `delegated_mission_report` sont inchangées.

## Ce qui n'est pas encore branché

Rien n'appelle encore ces types : le pont vers Live (quiet context / parole), l'envoi des observations, l'extension du
graphe et de `brain_config` viennent avec les Slices 03, 02 et 06, après la fusion de la Slice 02 de la tâche Duplex
(décision H1 : les fichiers de la voix ne sont pas touchés avant).
