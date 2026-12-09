# Slice 01 — Compatibilité GPT-Live 1.1

## Goal
Rendre l’adaptateur Duplex compatible avec gpt-live-1.1 sans modifier encore le mode assistant.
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
Registre, choix modèle, payloads, événements Live et tests.
### Out of Scope
Clonage, conversion externe, agent local alternatif, refonte non nécessaire du serveur Symphonia.
## Dependencies
00-project-manager
## Implementation Steps
Auditer le connecteur et ses valeurs codées en dur. Vérifier documentation et payloads réels; adapter les listes et le modèle à 1.1. Garder 1.0 seulement si compatibilité nécessaire. Vérifier les contrats d’ouverture, fermeture, transcript, audio et appends; ne pas confondre 500 octets locaux et limite fournisseur.
Utiliser `/caveman` et `/coding-guideline` pour toute modification de code.
## Files Likely Touched
voice_composition.py, voice_capabilities, voice_architecture_config, openai_live_frontend.py, live_frontend_session.py, tests Live.
## Architecture Constraints
Transport existant si compatible; aucun second pipeline TTS.
## Automated Validation
Fakes provider, fixtures de wire, tests de lifecycle/interruptions, session 1.1 réelle si accès.
Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.
## Acceptance Criteria
Une session Duplex 1.1 fonctionne, sans régression locale et sans changement automatique du PA.
## Documentation Updates
Docs architecture vocale et modèle supporté.
## Handoff Notes
Consigner dans LOG les preuves, fichiers, traces et écarts; escalader les conflits et blockers réels. Pas de faux statut ni d'auto-approbation.
