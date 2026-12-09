# Slice 04 — Réglages et écoute de voix

## Goal
Rendre les voix custom utilisables sans modifier manuellement la configuration.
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
Étendre l’écran voix existant : description, nom, création, aperçu, sélection, état d’erreur.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
03-prompt-voice-profiles
## Implementation Steps
Reprendre design et API settings canoniques. Afficher voix intégrées et voix custom, création explicite sans répétition, état pending/erreur. Écouter avec Live natif selon mécanisme compatible; indiquer éventuelle facturation session. Sélectionner et appliquer par switch contrôlé; ne pas ouvrir deux sorties audibles. Montrer le caractère synthétique; ne pas présélectionner le profil cartoon par défaut.
Utiliser `/caveman` et `/coding-guideline` pour toute modification de code. Utiliser `/impeccable` et un agent Claude si le host permet ce routage.
## Files Likely Touched
Control Center settings et tests UI, endpoints existants.
## Architecture Constraints
Pas de nouvelle page lourde ni éditeur audio; clés jamais client.
## Automated Validation
Tests UI et runtime de création, preview, changement, erreur, persistance, accessibilité, anciennes voix.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Parcours utilisable et sans perte de configuration, UI reflète état réel et refus explicites.
## Documentation Updates
Guide utilisateur, erreurs et migration.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
