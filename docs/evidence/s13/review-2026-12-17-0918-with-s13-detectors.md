# Maestro session review (2026-12-17T09:18:00+00:00 -> 2026-12-17T09:25:00+00:00)

- Trace events in window: 2958; all times UTC. Person words source: **user_turn**.
- Symphonia run journals: C:\Projects\AI\Symphonia\local_project\artifacts\agent-runs.

## 1. Scorecard vs Task acceptance

| Criterion | Target | Measured | Verdict |
|---|---|---|---|
| Real session of at least 10 exchanges | >= 10 exchanges with person speech | 24 | **PASS** |
| Chit-chat first word | < 1.5 s after end of speech, every turn | n=39, p50=0.1 s, p95=0.8 s, max=1.3 s, 0 over; end of turn from {'last_user_transcript': 40} | **PASS** |
| Request -> first content p50 | <= 15 s | 75.4 s over 4 answered requests | **FAIL** |
| Request -> first content p95 | <= 30 s | 85.2 s (max 85.2 s) | **FAIL** |
| Progress point when the turn exceeds 10 s | every PA turn > 10 s has a real progress point | 0/0 long turns had one | **NO DATA** |
| Lost answers | 0 (an answer after close is said at reopening or kept in context) | 0 never said, 0 after close | **NO DATA** |
| Empty acks per request | <= 1 | 0.0 per request, 0 requests with more than 1 | **NO DATA** |
| Delegated acknowledgements | 0 | 0 | **PASS** |
| Voice never talks over the person | 0 voice starts within 900 ms of a person word | 12 | **FAIL** |
| Progress never said | 0 | 3 | **FAIL** |

Failing: Request -> first content p50, Request -> first content p95, Voice never talks over the person, Progress never said.

## 2. Anomalies

| Id | Detector | Severity | Count |
|---|---|---|---|
| D3 | Voice speaking while the person is still talking / fragments close together (choppy turn-taking) | high | **2** |
| D4 | Unexpected sleep or lifecycle flip during the conversation | medium | **1** |
| D5 | Long silence after the person spoke | medium | **0** |
| D6 | Orb thinking while the voice is idle (only the PA works) | low | **1** |
| D7 | Contentless acknowledgements | medium | **0** |
| D8 | Truncated appends (voice.live.speech_truncated) | medium | **1** |
| D9 | Errors and warnings in the trace | medium | **7** |
| D10 | Missing expected events | medium | **2** |
| D11 | Slow or wasteful PA turns | medium | **0** |
| D12 | Speech interrupted before it was heard | medium | **2** |
| D15 | Speech-brain runs failed or slow | low | **10** |
| D17 | Person turn never handed to the brains (or slowly) | high | **0** |
| D18 | Speech SPEAK never said (or said very late) | high | **2** |
| D19 | Voice talks over the person (starts within FLOOR_HOLD_S of a person word) | high | **12** |
| D20 | Progress points said by the voice | medium | **3** |

### D3 - Voice speaking while the person is still talking / fragments close together (choppy turn-taking) (2)

_Clusters of >= 3 person fragments (<= 25 chars) each answered by the voice within 4 s of the previous one (`exchange.close_reason=user_spoke_again`); with S9 logs, turns that start within 800 ms of voice audio._

- `09:22:03.148` 3 short person fragments answered one by one within 0.9 s  {"fragments": ["rien en", "fait", ". C'est"], "voice": ["une", "lecture", "de l’activité"]}
- `09:22:02.922` 31 person turns flushed < 1.5 s after the previous one (fragmented turns from the provider)

### D4 - Unexpected sleep or lifecycle flip during the conversation (1)

_`voice.lifecycle.state` changes while the Live session is open, other than the first starting->active. A flip to `sleep` just after `active` means the conversation was put to sleep or restarted underneath the person._

- `09:18:32.599` active -> starting (voice_starting) after 14.0 s  {"preference": "sleep"}

### D6 - Orb thinking while the voice is idle (only the PA works) (1)

_`voice.visual displayed=thinking` stretches >= 4 s outside every audible span (voice speech, person speech). Since S8 the orb returns to `waiting` after 3 s of PA-only work, so anything above is a stuck colour (older traces: expected, but it is what the person sees as 'nothing is happening')._

- `09:18:10.330` orb thinking for 5.0 s while neither voice nor person was audible  {"brain_working": false, "brain_busy": false, "source": "activate>_activate_unattended"}

### D8 - Truncated appends (voice.live.speech_truncated) (1)

_Text handed to GPT-Live was cut at the provider's append bound: the tail was never given to the voice._

- `09:21:02.142` append truncated on channel commentary: 1/2 segments sent, 102 bytes dropped  {"speech_id": "87798fd7-aa58-4fbb-b382-7f5ba01f6ffa"}

### D9 - Errors and warnings in the trace (7)

_Every `level` warning/error event of the window, grouped by kind._

- `09:20:36.148` voice.speech.interrupted x2 (last 09:22:43.813): Speech interrupted  {"level": "warning"}
- `09:20:48.953` voice.floor_released x2 (last 09:22:47.711): Floor released without an addressing decision  {"level": "warning", "reasons": ["timeout"]}
- `09:18:02.434` calendar.backend x1 (last 09:18:02.434): Aucun agenda réel n'est configuré : les rendez-vous ne sont gardés qu'en mémoire et disparaissent à…  {"level": "warning", "reasons": ["calendar_backend_in_memory"]}
- `09:18:03.853` core.agenda.fetch_failed x1 (last 09:18:03.853): agenda illisible : rappels sur le dernier cache connu  {"level": "warning"}
- `09:20:36.146` voice.speech.output_stalled x1 (last 09:20:36.146): Aucune fin de sortie reçue dans le délai  {"level": "warning", "reasons": ["speech_output_stalled"]}
- `09:23:37.282` wake.openwakeword.slow_inference x1 (last 09:23:37.282): Inférence du mot d'éveil lente : 56.4 ms pour une trame de 80 ms (la boucle de capture est en retar…  {"level": "warning", "reasons": ["wake_inference_slow"]}
- `09:24:04.406` scene.view_unavailable x1 (last 09:24:04.406): Scène non lisible depuis le Control Center (patches) : Core injoignable : Connector is closed.  {"level": "warning", "reasons": ["core_unreachable"]}

### D10 - Missing expected events (2)

_Events a healthy turn emits and that are absent: first-audio measure, PA stages, Symphonia run journal, S9 logs._

- `09:19:35.396` exchange reflex with audio but no `voice.live.turn_first_audio`  {"said": "Euh nope, je crois que rien de tout ce que tu racontes n'est vrai. Là tu parles…"}
- `09:21:33.789` exchange reflex with audio but no `voice.live.turn_first_audio`  {"said": "Ouais, ouais, écoute euh enfin moi ce que je veux c'est que tu te mettes à jour…"}

### D12 - Speech interrupted before it was heard (2)

_`voice.speech.interrupted` with < 300 ms played: a progress point or answer spent for nothing (barge-in right after it started)._

- `09:20:36.148` speech result interrupted after 0 ms (unknown)  {"work": "speech_publication:speak:mann_9f3d14c32c53bbb2657494dac4d42033", "correlation": "greeting:jvl_71ed30d24c02e79e"}
- `09:22:43.813` speech result interrupted after 0 ms (interrupted)  {"work": "speech_publication:speak:mann_7cae8492864a843bdccf01a8d3d19f89", "correlation": "greeting:jvl_71ed30d24c02e79e"}

### D15 - Speech-brain runs failed or slow (10)

_`event-<agent>-<stamp>` Symphonia runs of the window with a non-completed status, a rejected output, or >= 20 s._

- `09:19:05.875` event-alfred_2-20261217091859376896: Speech run took 26.8 s
- `09:19:52.451` event-alfred_2-20261217091949378964: status completed, retries 1
- `09:19:52.451` event-alfred_2-20261217091949378964: Speech run took 37.5 s
- `09:20:45.501` event-alfred_2-20261217092042346380: Speech run took 24.3 s
- `09:21:36.374` event-alfred_2-20261217092132705134: status completed, retries 1
- `09:22:04.831` event-alfred_2-20261217092158041804: status completed, retries 1
- `09:22:04.831` event-alfred_2-20261217092158041804: Speech run took 44.5 s
- `09:22:57.228` event-alfred_2-20261217092251787577: status completed, retries 1
- `09:22:57.228` event-alfred_2-20261217092251787577: Speech run took 22.2 s
- `09:23:43.410` event-alfred_2-20261217092339810933: Speech run took 20.7 s

### D18 - Speech SPEAK never said (or said very late) (2)

_`core.brain.symphonia.speech.received` (speak / verbatim, queued) with no `voice.speech.started` of the same `speech_publication:<delivery>:<announcement_id>`. Since S12 nothing holds a publication for a PA turn: it is said as soon as the voice and the person are quiet._

- `09:19:35.335` Speech speak publication mann_8a1b8a459e9595f3574bcffa3b7027f1 queued for the voice, never said within 120 s
- `09:22:01.344` Speech speak publication mann_e1e623d6c4752a90af8d42c56f406054 queued for the voice, never said within 120 s

### D19 - Voice talks over the person (starts within FLOOR_HOLD_S of a person word) (12)

_`voice.live.utterance_sent` with `end_reason=voice_answered` and `quiet_ms` < 900: GPT-Live started answering a pause of the person. Since S13 the floor guard drops those outputs (`voice.live.floor_held`, 0 prevented in this window) and no `voice_answered` cut should remain below the threshold._

- `09:20:40.032` the voice started answering 716 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:5", "said": "Le résultat de quoi ?"}
- `09:21:30.128` the voice started answering 764 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:7", "said": "Ouais, ouais, écoute euh enfin moi ce que je veux c'est que tu te mettes à jour sur ce qu'il y a à …"}
- `09:22:02.623` the voice started answering 389 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:11", "said": ". Euh et dans mes décisions à valider eh bien ça ne pointe vers"}
- `09:22:03.822` the voice started answering 392 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:12", "said": "rien en fait. C'est"}
- `09:22:04.423` the voice started answering 360 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:13", "said": "cassé"}
- `09:22:35.933` the voice started answering 368 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:16", "said": ". Euh donc c'est casse-pied et quand je me déplace sur une page, je dois"}
- `09:22:36.330` the voice started answering 399 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:17", "said": "savoir"}
- `09:22:36.630` the voice started answering 301 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:18", "said": "où est la"}
- `09:22:37.924` the voice started answering 380 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:19", "said": "notification, sur quoi cli"}
- `09:22:38.561` the voice started answering 375 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:20", "said": "quer"}
- `09:22:50.557` the voice started answering 371 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:23", "said": "hein. À un moment que ce soit ultra urgent c'est pas à faire"}
- `09:22:51.352` the voice started answering 367 ms after the person's last word (< 900 ms): turn cut `voice_answered`  {"utterance": "live:b139d8f5-4895-464b-ab61-47476c811177:24", "said": ". Donc note-le dans les"}

### D20 - Progress points said by the voice (3)

_`voice.speech.started` on a `speech_progress:` work id. Since S13 progress is shown in the window only, never said._

- `09:19:36.144` progress speech said: speech_progress:pub:mann_8a1b8a459e9595f3574bcffa3b7027f1
- `09:22:02.233` progress speech said: speech_progress:pub:mann_e1e623d6c4752a90af8d42c56f406054
- `09:22:48.475` progress speech said: speech_progress:pub:mann_ddf94cfdb06c7254b97d6dceb7cbe12b

## 3. Conversation transcript

Person words are the reassembled utterance (all fragments), the voice line is what GPT-Live said (transcript), `DELEGATE` the request sent to the PA, `PA ANSWER` the PA's reply. `~` marks person text rebuilt from older logs.

| Time (UTC) | Lane | Text |
|---|---|---|
| 09:18:06.385 | SPEECH-BRAIN | Speech publication silent_context delivery=quiet outcome=queued (x12 within 0.0 s) |
| 09:18:13.267 | STATE | voice lifecycle -> starting (voice_connecting) |
| 09:18:14.146 | SESSION | Live session bound (b139d8f…) |
| 09:18:14.161 | SESSION | GPT-Live session config: model gpt-live-1.1, voice cedar, turn detection provider_managed, instructions 5635 chars |
| 09:18:15.295 | VOICE | Bonjour ! Comment allez-vous ? Je vous signale qu’on attend de vous de terminer le grill des cartes Bug, de retirer Virtual Computer d’alfred_2 et d’accepter le contrôle d’écran dans le dock, vous les voyez ? _(relayed)_ |
| 09:18:17.838 | SPEECH | result speech started (speech_opening:jvl_71ed30d24c02e79e) |
| 09:18:18.598 | STATE | voice lifecycle -> active |
| 09:18:29.755 | SPEECH | result speech completed (speech_opening:jvl_71ed30d24c02e79e) |
| 09:18:32.599 | STATE | voice lifecycle -> starting (voice_starting) |
| 09:18:33.596 | STATE | voice lifecycle -> active |
| 09:18:37.684 | VOICE | D’accord. Je vais voir ça. Euh, je comprends. On est jeudi 17, votre agenda et vos mails ne sont pas connectés, donc je ne peux rien confirmer de ce qui a été dit sur vos prochains jours. Pour Vatinel, le projet a bien été créé et une première mise à jour était attendue d’ici demain. Et pour le canal du Speech Brain, je ne l’ai pas encore vérifié _(reflex, first audio 1341 ms)_ |
| 09:18:41.597 | UTTERANCE | person turn handed to Core for both brains (65 chars, quiet, quiet 1215 ms, send 2 ms, 1 attempt(s)): Euh nope, je crois que rien de tout ce que tu racontes n'est vrai |
| 09:18:46.481 | UTTERANCE | person turn handed to Core for both brains (74 chars, quiet, quiet 1206 ms, send 1 ms, 1 attempt(s)): . Là tu parles de tes notes que tu as et le problème c'est que tu n'as pas |
| 09:18:53.005 | UTTERANCE | person turn handed to Core for both brains (91 chars, voice_answered, quiet 1120 ms, send 4 ms, 1 attempt(s)): vérifié dans Symphonia que tes notes étaient à jour. Il me semble que c'est ça ton problème |
| 09:18:53.020 | PERSON | Euh nope, je crois que rien de tout ce que tu racontes n'est vrai. Là tu parles de tes notes que tu as et le problème c'est que tu n'as pas vérifié dans Symphonia que tes notes étaient à jour. Il me semble que c'est ça ton problème _(231 chars, 1 fragment)_ |
| 09:19:19.850 | SPEECH-BRAIN | Speech publication silent_context delivery=quiet outcome=queued |
| 09:19:31.570 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:19:35.335 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:19:35.397 | VOICE | . Je fais vérifier l’état réel de ce que j’ai annoncé, vu que mes notes n’étaient pas à jour. _(relayed)_ |
| 09:19:36.144 | SPEECH | progress speech started (speech_progress:pub:mann_8a1b8a459e9595f3574bcffa…) |
| 09:19:47.014 | SPEECH | progress speech completed (speech_progress:pub:mann_8a1b8a459e9595f3574bcffa…) |
| 09:19:59.765 | VOICE | Je regarde. Vous avez raison, mes comptes rendus s’appuyaient sur des rapports de missions précédentes, sans relecture de l’état actuel de Symphonia. Je n’avais même jamais cherché « Vatinel » dans Symphonia. Une vérification en lecture seule est lancée, sur les catégories des agents, les instances de Roger Manager, sur les quatre cartes Todo créées et sur « Vatinel » partout, et une demande de validation de suppres… _(relayed, first audio 1537 ms)_ |
| 09:20:04.682 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:20:05.050 | UTTERANCE | person turn handed to Core for both brains (148 chars, quiet, quiet 1214 ms, send 57 ms, 1 attempt(s)): Ouais, ça a l'air beaucoup mieux hein. Ça a l'air d'être une... Ça a l'air de mieux marcher ces derniers changements. Je sais pas ce que t'en penses |
| 09:20:05.115 | PERSON | Ouais, ça a l'air beaucoup mieux hein. Ça a l'air d'être une... Ça a l'air de mieux marcher ces derniers changements. Je sais pas ce que t'en penses _(148 chars, 1 fragment)_ |
| 09:20:06.137 | SPEECH | result speech started (speech_publication:speak:mann_9f3d14c32c53bbb2657…) |
| 09:20:24.193 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:20:36.148 | SPEECH | result speech INTERRUPTED, unknown, played 0 ms (speech_publication:speak:mann_9f3d14c32c53bbb2657…) |
| 09:20:39.277 | VOICE | De la vérification en cours, celle qui confronte l’état réel dans Symphonia avec ce que _(reflex, first audio 799 ms)_ |
| 09:20:39.912 | PERSON | Le résultat de quoi ? Hum. _(26 chars, 2 fragments)_ |
| 09:20:40.032 | UTTERANCE | person turn handed to Core for both brains (21 chars, voice_answered, quiet 716 ms, send 2 ms, 1 attempt(s)): Le résultat de quoi ? |
| 09:20:44.312 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:20:44.961 | VOICE | je vous ai dit. On laisserait remonter les écarts, d’accord ? _(reflex, first audio 87 ms)_ |
| 09:20:44.975 | BARGE-IN | person cut the voice after 4618 ms (stop latency 34.1 ms, user_speech) |
| 09:20:46.146 | UTTERANCE | person turn handed to Core for both brains (4 chars, quiet, quiet 1203 ms, send 2 ms, 1 attempt(s)): Hum. |
| 09:21:01.179 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:21:01.301 | VOICE | Donc, c’est bien la vérification de l’état réel de Symphonia que j’ai lancée après votre remarque sur mes notes non revérifiées. Elle porte sur les catégories d’agents, les instances de Roger Manager, les quatre cartes Todo créées, la recherche de « Vatinel » et la suppression de Note. C’est bien cela que vous demandiez ? _(relayed)_ |
| 09:21:02.142 | TRUNCATION | append on commentary cut: 102 bytes dropped (1/2 segments) |
| 09:21:02.144 | SPEECH | result speech started (speech_publication:speak:mann_ee98aabc5c062b9b73e…) |
| 09:21:07.911 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:21:15.561 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:21:21.595 | SPEECH | result speech completed (speech_publication:speak:mann_ee98aabc5c062b9b73e…) |
| 09:21:24.391 | VOICE | Bien compris. Je regarde ça. _(reflex, first audio 865 ms)_ |
| 09:21:30.025 | PERSON | Ouais, ouais, écoute euh enfin moi ce que je veux c'est que tu te mettes à jour sur ce qu'il y a à faire dans Symphonia euh après euh voilà _(139 chars, 1 fragment)_ |
| 09:21:30.128 | UTTERANCE | person turn handed to Core for both brains (139 chars, voice_answered, quiet 764 ms, send 2 ms, 1 attempt(s)): Ouais, ouais, écoute euh enfin moi ce que je veux c'est que tu te mettes à jour sur ce qu'il y a à faire dans Symphonia euh après euh voilà |
| 09:21:33.789 | VOICE | J’ai lancé _(relayed, first audio 191 ms)_ |
| 09:21:39.734 | UTTERANCE | person turn handed to Core for both brains (94 chars, quiet, quiet 1205 ms, send 2 ms, 1 attempt(s)): Note euh dans le board qu'il y a un problème avec les notifications particulièrement dans Work |
| 09:21:48.335 | UTTERANCE | person turn handed to Core for both brains (134 chars, quiet, quiet 1200 ms, send 3 ms, 1 attempt(s)): . Euh donc déjà dans mes notifications que j'ai, j'ai depuis je sais pas combien de temps un truc qui s'appelle échec avec approbation |
| 09:21:58.832 | UTTERANCE | person turn handed to Core for both brains (189 chars, quiet, quiet 1204 ms, send 3 ms, 1 attempt(s)): . Euh j'ai des j'ai des erreurs dans les notifications mais qui ne disparaissent pas, elles sont là permanents. Et en plus c'est méga moche, ça prend toute la place et c'est super mal foutu |
| 09:22:01.344 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:22:02.222 | PERSON | Note euh dans le board qu'il y a un problème avec les notifications particulièrement dans Work. Euh donc déjà dans mes notifications que j'ai, j'ai depuis je sais pas combien de temps un truc qui s'appelle échec avec approbation. Euh j'ai des j'ai des erreurs dans les notifications mais qui ne disparaissent pas, elles sont là permanents. Et en plus c'est méga moche, ça prend toute la place et c'est super mal foutu. Euh et dans mes décisions à valider eh bien ça ne pointe vers rien en fait . C'est cassé _(507 chars, 5 fragments)_ |
| 09:22:02.233 | SPEECH | progress speech started (speech_progress:pub:mann_e1e623d6c4752a90af8d42c5…) |
| 09:22:02.623 | UTTERANCE | person turn handed to Core for both brains (63 chars, voice_answered, quiet 389 ms, send 2 ms, 1 attempt(s)): . Euh et dans mes décisions à valider eh bien ça ne pointe vers |
| 09:22:02.825 | VOICE | une _(reflex, first audio 100 ms)_ |
| 09:22:03.149 | VOICE | lecture _(reflex, first audio 80 ms)_ |
| 09:22:03.427 | VOICE | de l’activité _(reflex, first audio 99 ms)_ |
| 09:22:03.822 | UTTERANCE | person turn handed to Core for both brains (19 chars, voice_answered, quiet 392 ms, send 2 ms, 1 attempt(s)): rien en fait. C'est |
| 09:22:04.221 | VOICE | récente du board Home. Continuez, je vous écoute. _(reflex, first audio 68 ms)_ |
| 09:22:04.423 | UTTERANCE | person turn handed to Core for both brains (5 chars, voice_answered, quiet 360 ms, send 1 ms, 1 attempt(s)): cassé |
| 09:22:08.438 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_output_finished) |
| 09:22:08.893 | SPEECH | progress speech completed (speech_progress:pub:mann_e1e623d6c4752a90af8d42c5…) |
| 09:22:09.581 | VOICE | Vatin _(relayed, first audio 368 ms)_ |
| 09:22:12.443 | UTTERANCE | person turn handed to Core for both brains (30 chars, quiet, quiet 1209 ms, send 6 ms, 1 attempt(s)): Ouais, ouais. Euh donc du coup |
| 09:22:31.551 | UTTERANCE | person turn handed to Core for both brains (333 chars, quiet, quiet 1201 ms, send 2 ms, 1 attempt(s)): euh bah c'est casse-pied, euh j'ai cinq décisions soi-disant à prendre dans Work et pourtant euh dans la page Work je n'ai aucune notification active, d'ailleurs je n'ai rien en cours, j'ai aucune tâ… |
| 09:22:34.765 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued supersedes=2 |
| 09:22:35.723 | PERSON | Ouais, ouais. Euh donc du coup euh bah c'est casse-pied, euh j'ai cinq décisions soi-disant à prendre dans Work et pourtant euh dans la page Work je n'ai aucune notification active, d'ailleurs je n'ai rien en cours, j'ai aucune tâche, toutes mes tâches sont terminées en euh en cours, en attente, j'en ai aucune là-dedans. Donc je devrais pas avoir de notification. Euh donc c'est casse-pied et quand je me déplace sur une page, je dois savoir où est la notification , sur quoi cli quer Tu me coupes la parole là Tu tu me coupes la parole quand je parle hein . À un moment que ce soit ultra urgent c'est pas à faire . Donc note-le dans les _(639 chars, 30 fragments)_ |
| 09:22:35.926 | VOICE | el _(reflex, first audio 98 ms)_ |
| 09:22:35.933 | UTTERANCE | person turn handed to Core for both brains (72 chars, voice_answered, quiet 368 ms, send 6 ms, 1 attempt(s)): . Euh donc c'est casse-pied et quand je me déplace sur une page, je dois |
| 09:22:36.326 | VOICE | existe. _(reflex, first audio 102 ms)_ |
| 09:22:36.329 | SPEECH | result speech started (speech_publication:speak:mann_7cae8492864a843bdcc…) |
| 09:22:36.330 | UTTERANCE | person turn handed to Core for both brains (6 chars, voice_answered, quiet 399 ms, send 3 ms, 1 attempt(s)): savoir |
| 09:22:36.630 | UTTERANCE | person turn handed to Core for both brains (9 chars, voice_answered, quiet 301 ms, send 2 ms, 1 attempt(s)): où est la |
| 09:22:37.134 | VOICE | C’est un _(reflex, first audio 0 ms)_ |
| 09:22:37.924 | UTTERANCE | person turn handed to Core for both brains (26 chars, voice_answered, quiet 380 ms, send 3 ms, 1 attempt(s)): notification, sur quoi cli |
| 09:22:38.178 | VOICE | projet actif nommé « Vatinel – Veille réglementaire ». Il ne l’attend aucune validation, _(reflex, first audio 69 ms)_ |
| 09:22:38.561 | UTTERANCE | person turn handed to Core for both brains (4 chars, voice_answered, quiet 375 ms, send 1 ms, 1 attempt(s)): quer |
| 09:22:42.965 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:22:43.305 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_local_voice_gone) |
| 09:22:43.805 | BARGE-IN | person cut the voice after 5118 ms (stop latency 108.9 ms, user_speech) |
| 09:22:43.813 | SPEECH | result speech INTERRUPTED, interrupted, played 0 ms (speech_publication:speak:mann_7cae8492864a843bdcc…) |
| 09:22:43.906 | VOICE | Pardon de vous interrompre. Je vous écoute. _(reflex, first audio 0 ms)_ |
| 09:22:45.523 | UTTERANCE | person turn handed to Core for both brains (25 chars, quiet, quiet 1202 ms, send 40 ms, 1 attempt(s)): Tu me coupes la parole là |
| 09:22:47.125 | VOICE | Vous _(relayed, first audio 0 ms)_ |
| 09:22:48.475 | SPEECH | progress speech started (speech_progress:pub:mann_ddf94cfdb06c7254b97d6dce…) |
| 09:22:48.780 | UTTERANCE | person turn handed to Core for both brains (40 chars, quiet, quiet 1209 ms, send 2 ms, 1 attempt(s)): Tu tu me coupes la parole quand je parle |
| 09:22:48.791 | VOICE | avez raison _(reflex, first audio 12 ms)_ |
| 09:22:48.858 | VOICE | . _(reflex, first audio 105 ms)_ |
| 09:22:49.278 | VOICE | Je _(reflex, first audio 0 ms)_ |
| 09:22:50.557 | UTTERANCE | person turn handed to Core for both brains (60 chars, voice_answered, quiet 371 ms, send 4 ms, 1 attempt(s)): hein. À un moment que ce soit ultra urgent c'est pas à faire |
| 09:22:50.597 | VOICE | délè _(reflex, first audio 60 ms)_ |
| 09:22:50.772 | VOICE | gue _(reflex, first audio 94 ms)_ |
| 09:22:51.158 | VOICE | la création de la carte bug notifications à un agent Task de Symphonia. Continuez, je vous écoute. _(reflex, first audio 78 ms)_ |
| 09:22:51.352 | UTTERANCE | person turn handed to Core for both brains (23 chars, voice_answered, quiet 367 ms, send 3 ms, 1 attempt(s)): . Donc note-le dans les |
| 09:22:59.284 | BARGE-IN | speech too brief to interrupt, voice resumes (barge_in_output_finished) |
| 09:22:59.749 | SPEECH | progress speech completed (speech_progress:pub:mann_ddf94cfdb06c7254b97d6dce…) |
| 09:23:00.607 | UTTERANCE | person turn handed to Core for both brains (12 chars, session_closed, quiet 378 ms, send 9 ms, 1 attempt(s)): Bah non, euh |
| 09:23:01.533 | PERSON | Bah non, euh _(12 chars, 1 fragment)_ |
| 09:23:01.730 | SESSION | Live session stopped (b139d8f…) |
| 09:23:03.598 | STATE | voice lifecycle -> sleep |
| 09:23:23.656 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:23:57.809 | SPEECH-BRAIN | Speech publication speak delivery=speak outcome=queued |
| 09:23:58.624 | STATE | voice lifecycle -> starting (voice_connecting) |
| 09:23:59.532 | SESSION | Live session bound (beb4e37…) |
| 09:23:59.672 | SESSION | GPT-Live session config: model gpt-live-1.1, voice cedar, turn detection provider_managed, instructions 5635 chars |
| 09:23:59.875 | VOICE | D'abord. D’abord, _(relayed)_ |
| 09:24:00.658 | STATE | voice lifecycle -> active |
| 09:24:01.864 | SPEECH | result speech started (speech_publication:speak:mann_97aa6df2f96544d3dd0…) |
| 09:24:02.810 | SESSION | Live session stopped (beb4e37…) |

## 4. Orb and voice state timeline

### Orb (`voice.visual`, displayed colour)
76 raw colour changes, 28 lasting under 1 s (absorbed below). Review ends at the last Live session stop.


| From | To | Orb | Requested | brain working/busy | person voice | Set by |
|---|---|---|---|---|---|---|
| 09:18:10.330 | 09:18:15.316 (5.0 s) | thinking | thinking | False/False | False | activate>_activate_unattended |
| 09:18:15.316 | 09:18:16.915 (1.6 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:18:16.915 | 09:18:29.241 (12.3 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:18:29.241 | 09:18:35.114 (5.9 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:18:35.114 | 09:18:53.224 (18.1 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:18:53.224 | 09:18:56.673 (3.5 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:18:56.673 | 09:19:20.618 (23.9 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:19:20.618 | 09:19:46.512 (25.9 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:19:46.512 | 09:19:57.213 (10.7 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:19:57.213 | 09:20:05.321 (8.1 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:20:05.321 | 09:20:36.089 (30.8 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:20:36.089 | 09:20:37.762 (1.7 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:20:37.762 | 09:20:40.119 (2.4 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:20:40.119 | 09:20:45.779 (5.7 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:20:45.779 | 09:20:56.562 (10.8 s) | waiting | waiting | False/True | False | user_voice>_call_with |
| 09:20:56.562 | 09:20:58.626 (2.1 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:20:58.626 | 09:21:02.231 (3.6 s) | waiting | waiting | False/True | False | user_voice>_call_with |
| 09:21:02.231 | 09:21:21.091 (18.9 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:21:21.091 | 09:21:22.611 (1.5 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:21:22.611 | 09:21:30.228 (7.6 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:21:30.228 | 09:21:32.660 (2.4 s) | speaking | speaking | False/True | False | visual_speaking>_call |
| 09:21:32.660 | 09:22:04.863 (32.2 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:22:04.863 | 09:22:08.384 (3.5 s) | speaking | speaking | False/True | False | user_voice>_call_with |
| 09:22:08.384 | 09:22:10.663 (2.3 s) | waiting | waiting | False/True | False | visual_listening>_call |
| 09:22:10.663 | 09:22:38.994 (28.3 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:22:38.994 | 09:22:43.809 (4.8 s) | speaking | speaking | False/True | False | user_voice>_call_with |
| 09:22:43.809 | 09:22:51.781 (8.0 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:22:51.781 | 09:22:59.659 (7.9 s) | speaking | speaking | False/True | False | user_voice>_call_with |
| 09:22:59.659 | 09:23:02.110 (2.5 s) | listening | waiting | False/True | True | user_voice>_call_with |
| 09:23:02.110 | 09:23:57.876 (55.8 s) | sleep | sleep | False/False | False | _enter_rest>_mute_owned |
| 09:23:57.876 | 09:24:00.357 (2.5 s) | thinking | thinking | False/False | False | activate>_activate_unattended |
| 09:24:00.357 | 09:24:01.810 (1.4 s) | listening | waiting | False/False | True | user_voice>_call_with |
| 09:24:01.810 | 09:24:03.087 (1.3 s) | speaking | speaking | False/False | False | user_voice>_call_with |
| 09:24:03.087 | 09:24:07.810 (4.7 s) | sleep | sleep | False/False | False | _enter_rest>_mute_owned |

Time per orb state: speaking 115 s, listening 109 s, waiting 65 s, sleep 60 s, thinking 7 s.

### Voice lifecycle (`voice.lifecycle.state`)

| From | Duration | State | Code | Preference |
|---|---|---|---|---|
| 09:18:13.267 | 5.3 s | starting | voice_connecting | sleep |
| 09:18:18.598 | 14.0 s | active | - | sleep |
| 09:18:32.599 | 1.0 s | starting | voice_starting | sleep |
| 09:18:33.596 | 270.0 s | active | - | sleep |
| 09:23:03.598 | 55.0 s | sleep | - | sleep |
| 09:23:58.624 | 2.0 s | starting | voice_connecting | sleep |
| 09:24:00.658 | 7.2 s | active | - | sleep |

## 5. PA turns (Jarvis trace joined with Symphonia run journals)

### Utterance-lane PA turns (Symphonia Home runs of reason `conversation_turn`, joined to the person's utterances by time and id)

| # | Run start (UTC) | Utterance end -> run | Run | Status | Passes | Model | Utterances handled |
|---|---|---|---|---|---|---|---|
| 1 | 09:19:01.957 | 20.4 s | 9.8 s | completed | 1 | claude-sonnet-5-5 | 3 (#1, 2, 3) |
| 2 | 09:19:17.287 | no utterance (event / wake) | 29.5 s | completed | 2 | claude-sonnet-5-5 | 0 (#-) |
| 3 | 09:20:16.637 | 11.6 s | 20.1 s | completed | 1 | claude-sonnet-5-5 | 1 (#4) |
| 4 | 09:20:44.933 | 4.9 s | 16.6 s | completed | 1 | claude-sonnet-5-5 | 2 (#5, 6) |
| 5 | 09:21:08.746 | no utterance (event / wake) | 11.0 s | completed | 1 | claude-sonnet-5-5 | 0 (#-) |
| 6 | 09:21:34.871 | 4.7 s | 38.1 s | completed | 2 | claude-sonnet-5-5 | 8 (#7, 8, 9, 10, 11, 12, 13, 14) |
| 7 | 09:22:20.029 | no utterance (event / wake) | 39.9 s | completed | 2 | claude-sonnet-5-5 | 0 (#-) |
| 8 | 09:23:05.998 | no utterance (event / wake) | 30.0 s | completed | 2 | claude-sonnet-5-5 | 0 (#-) |

| # | Delegated (UTC) | Submit->PA | Dispatch->run | Run | Run->done | PA turn | PA->said | Model | Effort | Passes | Tools (approx. ms) | Retries | Answer chars |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|

### Speech-brain runs in the window

| Start (UTC) | Run | Total | Passes | Model | Effort | Final answer |
|---|---|---|---|---|---|---|
| 09:18:08.416 | `event-alfred_2-20261217091806173896` | 13.0 s | 1 | claude-sonnet-5-5 | rapid | Contexte de session republié. |
| 09:19:05.875 | `event-alfred_2-20261217091859376896` | 26.8 s | 2 | claude-sonnet-5-5 | rapid | Contexte rafraîchi, marqué comme non vérifié ; aucune réponse vocale nécessaire. |
| 09:19:52.451 | `event-alfred_2-20261217091949378964` | 37.5 s | 3 | claude-sonnet-5-5 | rapid | Aucune publication : le dernier propos est un commentaire de la personne, sans … |
| 09:20:45.501 | `event-alfred_2-20261217092042346380` | 24.3 s | 2 | claude-sonnet-5-5 | rapid | Réponse publiée : la vérification est lancée, son résultat n'est pas encore rev… |
| 09:21:14.204 | `event-alfred_2-20261217092111103830` | 16.4 s | 2 | claude-sonnet-5-5 | rapid | Rien à annoncer : la vérification est toujours en cours et vous en avez déjà ét… |
| 09:21:36.374 | `event-alfred_2-20261217092132705134` | 19.6 s | 2 | claude-sonnet-5-5 | rapid | Rien à publier : les deux demandes (mise à jour sur Symphonia, note sur le Boar… |
| 09:22:04.831 | `event-alfred_2-20261217092158041804` | 44.5 s | 3 | claude-sonnet-5-5 | rapid | Résultat annoncé une seule fois (report:84ef112eda284353871a3c35b6c1911a). Les … |
| 09:22:57.228 | `event-alfred_2-20261217092251787577` | 22.2 s | 2 | claude-sonnet-5-5 | rapid | Rien à publier : la demande de noter le bug des notifications est déjà prise en… |
| 09:23:43.410 | `event-alfred_2-20261217092339810933` | 20.7 s | 2 | claude-sonnet-5-5 | rapid | Résultat annoncé. |

Speech run passes: 19 over 9 runs (2.1 per run, max 3; a pass beyond the first is a repeated output).

### Symphonia server log, warnings and errors in the window

| Severity | Count | Message |
|---|---|---|
| warn | 23 | shadow: this copy has no capacity; recorded, runs |
| error | 16 | agent protections could not be read |
| error | 15 | Version-aware Task could not resolve its active version; it is listed without a plan rather than dropped from the Work … |
| warn | 13 | run charged: unattributed (no_principal) |
| warn | 11 | chat service used compatibility interface settings fallback |
| error | 2 | page_attention_questions_read_failed |
| warn | 1 | work task-run prefetch failed |
| error | 1 | the Default Project's canonical sources could not be enrolled |
| warn | 1 | work_performance_task_type_unresolved |
| warn | 1 | task landing for DOCK_EMETTEUR_DES_QUESTIONS: failed at catch_up (GIT-405) |
| warn | 1 | task landing for SUIVI_DEPENSES_PAR_AGENT: failed at catch_up (GIT-405) |
| warning | 1 | document libraries are LEXICAL only: the local embedding model is not available here |

## 6. Latency tables (bench)

| Measure | n | p50 (s) | p95 (s) | max (s) |
|---|---|---|---|---|
| chit_chat_speech_end_to_first_audio_s | 39 | 0.1 | 0.8 | 1.3 |
| delegated_speech_end_to_first_audio_s | 0 | - | - | - |
| ack_audio_after_delegation_s | 0 | - | - | - |
| pa_dispatch_s | 0 | - | - | - |
| pa_turn_s | 0 | - | - | - |
| pa_done_to_spoken_s | 0 | - | - | - |
| first_content_s | 0 | - | - | - |
| request_to_answer_s | 0 | - | - | - |

