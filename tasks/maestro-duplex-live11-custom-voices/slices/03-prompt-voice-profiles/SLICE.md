# Slice 03 — API et profils de voix originales

## Goal
Créer et réutiliser une voix à partir d’une description; appliquer le profil à Live 1.1.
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
API serveur, persistance minimale, built-in et custom ID, switch sûr.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
02-reflex-symphonia-core
## Implementation Steps
Vérifier type=prompt et champs actuels, permissions/ZDR. Implémenter création explicite, erreurs et conservation ID/description. Valider les profils intégrés et personnalisés; inclure description dans instructions de performance. Démarrer la nouvelle session avec le bon objet voice; restaurer contexte et garder le Core. Ne pas recréer à chaque lancement. Fournir un exemple cartoon adulte français original.
Utiliser `/caveman` et `/coding-guideline` pour toute modification de code.
## Files Likely Touched
Adaptateur OpenAI, services settings/voice, modèles et tests; exacts à déterminer.
## Architecture Constraints
Clés backend uniquement, pas d’audio de référence, pas d’imitation exacte. Pas de migration destructive; profil précédent intact si erreur.
## Automated Validation
Fake API succès/erreurs/quota, fixture session, répétition/restart/switch, ZDR et absence de secret logs; essai réel contrôlé si accès.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Profil créé une fois, enregistré, sélectionnable et réutilisé; changement via nouvelle session, Core intact.
## Documentation Updates
Contrat profil, droits, coûts et procédure de validation.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
