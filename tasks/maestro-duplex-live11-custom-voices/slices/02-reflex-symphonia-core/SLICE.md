# Slice 02 — Duplex assistant et délégation Core

## Goal
Duplex devient la composition cible du mode assistant avec Symphonia comme seul Core.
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
D04 révisé, prompt réflexe, gardes, corrélation, historique et dégradation.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
01-live11-adapter
## Implementation Steps
Adapter containment et résolveur commun (UI/status/switch). Brancher LiveDelegationController en brain_orchestration=true vers le BrainOrchestrator et PA existants. Conserver fermées les routes locales et spéculatives. Définir le contrat de réflexes, tests d’adressage, synchroniser contexte canonique sans messages fictifs. Gérer correction, annulation, sortie tardive, idempotence et panne. Activer défaut derrière gate explicite; coordonner rollback.
Utiliser `/caveman` et `/coding-guideline` pour toute modification de code.
## Files Likely Touched
assistant_containment.py, voice_composition.py, live_delegation.py, live_frontend_session.py, live_prompt.py, tests containment/brain turns; contrat docs/symphonia-assistant-mode.md.
## Architecture Constraints
Ne pas promettre délégation parfaite par prompt. Empêcher actions hors Core et confirmations non vérifiées; réduire les réponses de fond autonomes et mesurer les échecs.
## Automated Validation
Faux PA et Live : salut, question privée, action, clarification, interruption, double événement, panne, reconnexion, traces de délégation et preuves de refus local.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Une demande métier passe une fois par le PA; réponse réflexe rapide; retour parlé cohérent; panne explicite et aucun agent local alternatif.
## Documentation Updates
Réviser D04, contrat assistant §3/5, diagramme et politique prompt.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
