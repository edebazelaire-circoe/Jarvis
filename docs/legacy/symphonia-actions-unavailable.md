# Actions Maestro soldées `unavailable` — provisoire

**Introduit :** tâche `jarvis-symphonia-pa-integration-v1`, Slice 02 (2026-11-27). Contrat :
`docs/symphonia-assistant-mode.md` § 10 et, côté Symphonia, `docs/concepts/maestro-interface.md` § 8.

## Ce qui est provisoire

Core enregistre sa Maestro Session avec un manifeste **vide** et tient le long-poll `…/actions` pour garder le bail.
Toute action que Symphonia y remettrait quand même est soldée aussitôt `unavailable`
(`error.code` = `maestro_capability_unavailable`, `SymphoniaConnection._answer_unavailable`, trace `warning`
`core.brain.symphonia.action_unavailable`). Une action échue n'est pas soldée (le serveur l'a déjà soldée `timeout`).
Test : `tests/unit/test_symphonia_brain_backend.py::test_an_action_handed_out_before_slice_04_is_answered_unavailable`.

## Pourquoi

Le canal d'actions et la liste blanche des capacités locales appartiennent à la Slice 04. Sans réponse, une action
attendrait son échéance ; `unavailable` dit tout de suite au PA que la capacité ne peut pas s'exécuter (contrat
Symphonia § 8.3 : jamais de succès fabriqué).

## Condition de retrait

Quand la Slice 04 déclare un manifeste non vide et branche son exécuteur par `SymphoniaConnection(action_handler=…)` :
retirer `_answer_unavailable` comme défaut (ou le garder pour les seules capacités hors liste blanche), mettre à jour
§ 10 du contrat client et supprimer cette page.
