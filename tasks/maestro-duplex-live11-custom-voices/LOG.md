# LOG

Journal réservé aux agents d’exécution.

- 2026-12-08 — Agent 0 (Linux VPS) opened the handoff. Origin: **remote** (`maestro-duplex-live11-custom-voices-20261208T201730Z-1-001.zip`, downloaded by the Human, unpacked here unchanged, 30 files). Target repository: **Jarvis** (Maestro). Branch `task/maestro-duplex-live11-custom-voices` created from `origin/main` `ab8ee20` (merge of `task/maestro-barge-in-and-sleep-timer`), in `~/Projects/Jarvis-worktrees/maestro-duplex-live11-custom-voices`, like the previous Maestro tasks. Jarvis has no `dev`: its integration target is `main`.
- 2026-12-08 — **Handoff folder lives in the Jarvis task branch**, not in Symphonia `tasks/`: the work is Jarvis-only (no server change presumed by the handoff), and the Symphonia checkout is on another task's branch. Fallback recorded per `handle-task`.
- 2026-12-08 — **Drive queue not moved.** The `gdrive` MCP server does not start on this VPS (`SYMPHONIA_PYTHON` unset, no Drive token), as on 2026-11-29. The Human moves the archive `to-do` → `current`.
- 2026-12-08 — Baseline, Jarvis `ab8ee20`: containment, Live delegation, OpenAI Live frontend (+review, sideband), Duplex review, back-brain and brain delegation unit tests — 164 passed.
