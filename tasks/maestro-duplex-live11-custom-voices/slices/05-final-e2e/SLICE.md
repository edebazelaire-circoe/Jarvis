# Slice 05 — Convergence et validation vocale

## Goal
Prouver le comportement intégré avant de déclarer le nouveau défaut livré.
## Context
Lire README, docs/00 à 05 et sources canoniques; vérifier l'état réel avant de modifier.
## Canonical Concepts
- Maestro client (repository name still Jarvis): `edebazelaire-circoe/Jarvis`, observed `main`; PM resolves actual integration branch before editing.
- `docs/symphonia-assistant-mode.md` §§3,5; `jarvis/runtime/assistant_containment.py`; `jarvis/runtime/voice_composition.py`.
- `jarvis/runtime/live_frontend_session.py`, `live_delegation.py`; `jarvis/adapters/openai_live_frontend.py`; `jarvis/domain/live_prompt.py`; `jarvis/runtime/voice_stack.py`; `jarvis/v2_config.py`.
- `tests/unit/test_symphonia_assistant_containment.py`; existing Live and back-brain tests; discover exact filenames on the current branch.
- Symphonia server contract `docs/concepts/maestro-interface.md` (other repo, inspect current branch only if needed; no server change presumed).
- Provider docs (checked 2026-12-08): https://developers.openai.com/api/docs/models/gpt-live-1.1 ; https://developers.openai.com/api/docs/guides/custom-voices ; https://developers.openai.com/api/docs/guides/live-delegation ; https://developers.openai.com/api/docs/guides/live-conversations ; https://developers.openai.com/api/reference/resources/live/methods/create .
## Scope
### In Scope
Recette fake et réelle, traces et validation humaine.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
04-voice-settings
## Implementation Steps
Comparer baseline continuous_brain et Duplex 1.1 avec mêmes tâches. Exercices français, parole simultanée, silence, correction, question au PA, panne et voix changée. Mesurer délais, stabilité, doublons; contrôler conservation du PA et actions. Réaliser QA machine avant écoute humaine, consigner preuves et blockers.
Utiliser `/caveman` et `/coding-guideline` pour toute modification de code.
## Files Likely Touched
Tests e2e, scripts de recette, docs, LOG.
## Architecture Constraints
Pas de résultat réel inventé; garder rollback explicite et pas de changement du local non demandé.
## Automated Validation
Suites pertinentes + vrai fournisseur et PA si accès; QA et trace réelle.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Défaut confirmé après preuves; aucune régression bloquante; profil français jugé utilisable ou retour précis à itérer.
## Documentation Updates
Documentation du défaut, dépannage, résultats et limitations.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
