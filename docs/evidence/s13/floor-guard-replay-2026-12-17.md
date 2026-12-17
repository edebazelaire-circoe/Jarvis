# Floor guard replay, trace 2026-12-17 09:18-09:25Z (40 replies with a measured first audio)

Gap = `voice.live.turn_first_audio.speech_end_to_first_audio_ms` (reply first audio after the person's last transcribed word; p50 83 ms).
"Person resumed" = the next `voice.live.exchange` of that reply closed `user_spoke_again` within the remaining hold.

| Policy | Replies kept at once | Kept after a delay | Dropped |
|---|---|---|---|
| DROP at first audible chunk (first version, rejected) | 2 | 0 | **38 of 40** (the voice would go mute: GPT-Live does not answer twice) |
| BUFFER (final) | 2 | 22 (delay p50 819 ms, p95 870 ms, max 873 ms, always <= FLOOR_HOLD_S) | 16 (person spoke again during the hold: the fragmented burst of 09:22:02-09:22:51) |

Approximation: person word times are those of the exchange closes (no per-word trace); the hold is 900 ms.
