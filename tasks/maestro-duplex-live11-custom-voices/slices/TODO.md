# TODO — ordre de départ

Démarrer par 00; pas de dispatch avant READY. Types de tâche à résoudre par le PM.

- [ ] [00-project-manager — Readiness et orchestration](00-project-manager/SLICE.md) — dépend de aucune
- [ ] [01-live11-adapter — Compatibilité GPT-Live 1.1](01-live11-adapter/SLICE.md) — dépend de 00-project-manager
- [ ] [02-reflex-symphonia-core — Duplex assistant et délégation Core](02-reflex-symphonia-core/SLICE.md) — dépend de 01-live11-adapter
- [ ] [03-prompt-voice-profiles — API et profils de voix originales](03-prompt-voice-profiles/SLICE.md) — dépend de 02-reflex-symphonia-core
- [ ] [04-voice-settings — Réglages et écoute de voix](04-voice-settings/SLICE.md) — dépend de 03-prompt-voice-profiles
- [ ] [05-final-e2e — Convergence et validation vocale](05-final-e2e/SLICE.md) — dépend de 04-voice-settings
