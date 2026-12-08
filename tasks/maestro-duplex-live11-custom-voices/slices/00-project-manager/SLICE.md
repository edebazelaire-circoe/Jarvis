# Slice 00 — Readiness et orchestration

## Goal
Vous êtes le Project Manager et orchestrateur. Exécutez vous-même cette slice, sans délégation.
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
Audit aveugle du repo, état des tâches concurrentes, branche et accès; arbitrage des contrats, types et dépendances.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
Aucune.
## Implementation Steps
1. Faire un audit indépendant à partir des objectifs des slices AVANT de lire les conclusions docs/05.
2. Comparer l’audit au handoff, identifier le périmètre et les vrais blockers, vérifier le contrat Live réel et le PA.
3. Résoudre le catalogue Workspace Task Type réel pour chaque slice (aucun type inventé), les agents étant attribués par le host.
4. Déclarer READY, CONTEXT_REWORK_REQUIRED, CONFLICT ou HUMAN_DECISION_REQUIRED; ne dispatcher qu’en READY. Réparer le plan, scinder/réordonner/ajouter/superséder des slices, sans code produit. Faire un contrôle de fraîcheur avant chaque dispatch.
5. Orchestrer les QA, arbitrer les preuves, éviter l’édition concurrente de la composition.
Ne pas modifier le code produit.
## Files Likely Touched
Handoff uniquement; repo en lecture.
## Architecture Constraints
Pas de code produit par le PM; aucun dispatch sous READY.
## Automated Validation
Vérifier DAG, contrat, catalogue et branche, tests de référence et disponibilité d’un accès fournisseur approuvé.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Décision readiness justifiée; types résolus et plan exécutable, ou blocage explicite.
## Documentation Updates
LOG et handoff si corrections nécessaires.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
