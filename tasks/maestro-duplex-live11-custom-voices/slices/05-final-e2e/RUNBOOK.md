# Recette Windows — Duplex GPT-Live 1.1 et voix originales (Slice 05)

Pour le Human, sur le PC Windows qui porte la clé OpenAI (décision Q1 : aucune clé sur le VPS). Durée : ~45 min.
Le Duplex est **le défaut du mode assistant, livré sous réserve de cette recette** : rien n'est confirmé tant que
HV-05-01 et HV-05-02 ne sont pas passées.

## 0. Prérequis

1. Récupérer la branche : `git fetch` puis `git switch task/maestro-duplex-live11-custom-voices` et `git pull` dans le
   dépôt Jarvis du poste.
2. Clé OpenAI enregistrée dans **Réglages › Connexions › Fournisseurs** (édition produit ; en édition complète la page
   s'appelle **Plugins & MCP**). La clé doit avoir accès à GPT-Live.
3. Pour créer une voix : l'organisation de la clé **ne doit pas être en Zero Data Retention** (sinon la création est
   refusée en 403 ; l'écoute et les séances restent possibles avec une voix intégrée).
4. Relancer Maestro vous-même (aucun agent ne le fait) pour qu'il prenne la branche.

## 1. Recette machine contre le vrai fournisseur (≈ 2 min, ≈ 0,10 $)

Depuis la racine du dépôt (PowerShell) :

```powershell
.venv\Scripts\python.exe scripts\maestro_duplex_recette.py                                  # le plan, rien de facturé
.venv\Scripts\python.exe scripts\maestro_duplex_recette.py --create-voice --steps all
```

- `--create-voice` crée **une** voix « Comédie animée » (1 des 100 voix de l'organisation) et la range dans le bac à
  sable ; relancé, il la reprend sans rien recréer. Pour réutiliser une voix déjà créée dans les Réglages :
  `--voice-id voice_…` au lieu de `--create-voice`.
- Le script lit la clé (lecture seule) dans `OPENAI_API_KEY` ou les réglages du Control Center ; il ne démarre ni
  n'arrête le Maestro du poste ; son Core de test vit dans `evidence\recette\sandbox`.
- Sorties : `tasks\maestro-duplex-live11-custom-voices\slices\05-final-e2e\evidence\recette\recette.json`,
  `recette.md`, `preview-*.wav`. Aucune clé dedans.

Ce que chaque étape prouve :

| Étape | Preuve attendue |
| --- | --- |
| `session` | une séance `gpt-live-1.1` s'ouvre ; `echoed_model` (alias ou instantané daté) et `echo_accepted_by_adapter: true` ; `billed_seconds` présent |
| `delegation` | la question privée est déléguée (`delegations` non vide), **un** tour PA, la réponse part en ≥ 2 segments `commentary` sur le `delegation_id`, tous accusés ; timings `submit_ms`, `pa_result_ms`, `first_audio_ms` |
| `custom-session` | `voice_sent = {"id": "voice_…"}`, `performance_note_sent: true`, la séance démarre |
| `preview` | une phrase en `commentary` hors délégation (`delegation_id: null`) est dite **sans audio d'entrée** ; WAV à écouter |
| `unknown-voice` | forme du refus d'une voix inconnue (`errors` ou fermeture) et `fallback_started: true` |

## 2. HV-05-01 — Écoute et choix de la voix (≈ 15 min)

1. Écouter `preview-voice_….wav`, puis dans **Réglages › Personnalisation › Voix & transcription**, bloc
   « Voix de Maestro (GPT-Live) », « Écouter » la voix créée et deux voix intégrées.
2. Si besoin, créer deux ou trois descriptions proches (bouton « Créer une voix originale ») et les écouter.
3. Choisir la voix retenue (une bascule de Voix, attendre « Bascule demandée »).
4. Parler plusieurs minutes avec Maestro et faire dire : une **question**, une **affirmation**, une phrase
   d'**humour**, une phrase d'**émotion** (joie, déception), une **pause** longue au milieu d'une phrase.
5. Juger : naturel, articulation, stabilité de l'identité d'une phrase à l'autre, caractère du profil. Retenir le
   profil ou dire précisément quoi ajuster (débit, grave, nasalité, jeu).

## 3. HV-05-02 — Conversation continue avec le PA (≈ 20 min)

Mode assistant, composition **Duplex GPT-Live (par défaut)**.

1. « Bonjour Maestro » → réponse immédiate, **aucun** tour PA (rien dans le fil Symphonia).
2. Question métier : « Quel est mon prochain rendez-vous ? » → Maestro dit qu'il demande, puis la réponse du PA.
3. Demande d'action (« Envoie un mail à … ») → **rien** n'est confirmé avant la réponse du PA.
4. Correction en cours de phrase (« jeudi… non, vendredi ») → le PA reçoit la demande corrigée, une fois.
5. **Couper la parole** de Maestro pendant une réponse du PA, puis reprendre → noter si la réponse coupée est
   reprise, résumée ou perdue (décision à confirmer : en Duplex la réponse reste donnée à GPT-Live).
6. Silence de 20 s, puis reprise → Maestro ne parle pas seul ; la reprise est naturelle.
7. **Changer de voix** au milieu (étape 2.3) puis poser une question qui fait référence à la précédente → même
   conversation PA (le PA se souvient), nouvelle voix.
8. Couper Symphonia (ou le réseau) puis poser une question → Maestro dit que l'assistant est indisponible, rien
   d'inventé.
9. **Retour arrière** : dans le même bloc, contrôle « Composition de la voix » → **Continu (retour arrière)** (un
   clic, la Voix redémarre). Refaire 1 à 6 et comparer rythme, interruptions et latence ressentie. Revenir à Duplex
   (un clic).

## 4. Ce qu'il faut regarder dans les traces

Journal de la Voix (`runtime\trace.jsonl` du poste, ou Avancé & Diagnostics) :

- `voice.live.exchange` : `kind` ; les lignes `reflex` (`answered_without_delegation: true`) doivent toutes être des
  salutations, accusés, clarifications ou attentes — **jamais un fait ni une confirmation** ; `reflex_count`.
- `voice.live.delegation` : `submit_ms` (délégation → Core), `pa_result_ms` (délégation → réponse du PA),
  `first_audio_ms` `phase=ack` (temps jusqu'au premier audio utile) et `phase=result` (réponse du PA → voix).
- `voice.live_voice.applied` / `voice.live_voice.refused`, `voice.assistant_mode.contained` (`composition`).

## 5. Dépannage

| Symptôme | Cause probable | Que faire |
| --- | --- | --- |
| Recette : `no_key` | pas de clé lisible | `OPENAI_API_KEY` dans la session PowerShell, ou `--settings <chemin>` |
| Création 403 | organisation en Zero Data Retention, ou clé sans accès aux voix | autre organisation, ou `--voice-id` d'une voix existante |
| `session` : échec « unexpected Live model » | l'écho n'est ni l'alias ni un instantané daté | envoyer `recette.json` à agent 0 (écho à accepter explicitement) |
| `unknown-voice` : `fallback_started: false` | le refus n'a pas la forme attendue | envoyer `recette.json` (la forme réelle du refus y est) |
| `delegation` : pas de délégation | GPT-Live a répondu seul à une question privée | relancer une fois ; si répété, envoyer le rapport (règles à renforcer) |
| Maestro dit « l'assistant est indisponible » | Symphonia ou Core injoignable | vérifier Symphonia ; c'est le comportement attendu |
| Voix choisie non entendue | voix refusée, reprise de la précédente | page voix : ligne « refusée » ; journal `voice.live_voice.refused` |

## 6. Ce qu'il faut renvoyer à agent 0

1. `evidence\recette\recette.json` et `recette.md` (les WAV seulement si la voix pose problème).
2. Pour HV-05-01 : la voix retenue (id et nom) ou l'ajustement demandé.
3. Pour HV-05-02 : passé / à reprendre, étape par étape (1 à 9), et ce qui a été entendu à l'étape 5.
4. Un extrait du journal autour d'un échange qui a surpris (lignes `voice.live.exchange` et `voice.live.delegation`).
