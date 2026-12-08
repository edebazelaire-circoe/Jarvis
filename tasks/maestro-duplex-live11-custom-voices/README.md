# Maestro — Duplex GPT-Live 1.1 et voix personnalisées

Projet produit : Maestro (dépôt et dossier historique Jarvis). Objet : mettre le mode Duplex natif par défaut en assistant Symphonia, garder le PA comme Core et permettre de créer et sélectionner une identité vocale originale via Prompt-to-Voice. Origine : échange vocal du 8 décembre 2026. Aucun clonage ni conversion externe.

Démarrer par `slices/TODO.md`, puis `00-project-manager/SLICE.md` dans `slices/`. Le PM valide les contrats, la branche, le catalogue Workspace Task Type et les accès avant de distribuer. Ne pas modifier la branche main directement sans suivre le workflow du repo. `task.json` et les metadata décrivent la planification, pas un état d'exécution. Les types non vérifiés sont explicitement null et bloquent leur dispatch tant que le PM n'a pas résolu les types réels.

Every implemented slice gets `qa-verification`; code changes add `code-review`; user-visible/runtime behavior adds `runtime-validation`; agent prompts, tools, routing, modules or runtime add `agent-trace-analysis` with real trace evidence. QA reports evidence and findings; PM decides approval, rework, continuation, new slice, Issue or escalation. Regressions introduced by the slice block completion and cannot be parked in Issues. Human validation is not a replacement for QA: maximize machine checks and resolve all machine-detectable failures first.

- Maestro client (repository name still Jarvis): `edebazelaire-circoe/Jarvis`, observed `main`; PM resolves actual integration branch before editing.
- `docs/symphonia-assistant-mode.md` §§3,5; `jarvis/runtime/assistant_containment.py`; `jarvis/runtime/voice_composition.py`.
- `jarvis/runtime/live_frontend_session.py`, `live_delegation.py`; `jarvis/adapters/openai_live_frontend.py`; `jarvis/domain/live_prompt.py`; `jarvis/runtime/voice_stack.py`; `jarvis/v2_config.py`.
- `tests/unit/test_symphonia_assistant_containment.py`; existing Live and back-brain tests; discover exact filenames on the current branch.
- Symphonia server contract `docs/concepts/maestro-interface.md` (other repo, inspect current branch only if needed; no server change presumed).
- Provider docs (checked 2026-12-08): https://developers.openai.com/api/docs/models/gpt-live-1.1 ; https://developers.openai.com/api/docs/guides/custom-voices ; https://developers.openai.com/api/docs/guides/live-delegation ; https://developers.openai.com/api/docs/guides/live-conversations ; https://developers.openai.com/api/reference/resources/live/methods/create .
