# REVIEW — Maestro : Duplex GPT-Live 1.1 et voix originales (demande de revue Human)

Branche Jarvis `task/maestro-duplex-live11-custom-voices`, partie de `main` `ab8ee20`, poussée. Rédigé le 2026-12-09
par agent 0. La tâche reste ouverte : rien n'est mergé, archivé ni déplacé avant l'acceptation explicite du Human.

## 1. État des Slices

| Slice | État | Commits |
| --- | --- | --- |
| 00 Readiness | faite : verdict READY sur fakes, décisions Q1-Q3 du Human | LOG |
| 01 GPT-Live 1.1 | acceptée | `S1` × 4 (`d724d2c`..`6cd68d8`) |
| 02 Duplex assistant, PA seul Core | acceptée | `S2` × 4 (`6f9dba3`..`04ecf0f`) |
| 03 Voix originales (Prompt-to-Voice) | acceptée | `S3` × 3 (`a5274c2`..`dbf5714`) |
| 04 Réglages de voix | acceptée | `S4` × 6 (`3a83407`..`16a5cc6`) |
| 05 Convergence | **machine faite ; preuve réelle = recette Windows** (décision Q1) | `S5` × 5 (`a52fa47`..`2894ddd`) |
| Gate | rouges remis au vert | `S0` × 67 (dont 3 + 6 défauts produit hors périmètre, voir LOG) |

## 2. Ce que la personne obtient

- En mode assistant Symphonia, Maestro parle en **Duplex GPT-Live 1.1** par défaut ; le PA Symphonia reste le seul
  Core (chaque demande métier = un tour PA, les réflexes ne lui sont pas transmis mais tracés localement : Q3).
- Retour arrière en un clic dans **Réglages › Personnalisation › Voix de Maestro** : « Continu » (`continuous_brain`) ;
  Simple et Front Brain restent verrouillés (Q2).
- **Voix originales** : création par description (OpenAI Prompt-to-Voice, aucun clonage), écoute, choix, retrait local ;
  coût, limite de 100 voix et incompatibilité ZDR dits sur la page. Un refus du fournisseur garde la voix précédente.

## 3. Preuves machine

- Tests de la tâche : contrat de wire 1.1, délégation Duplex vers le PA, inventaire et création de voix, routes
  `/api/voices`, interface (26 tests JS, 2 parcours Chrome, captures `slices/04-voice-settings/evidence/`),
  convergence des deux compositions contre le faux PA (`tests/integration/test_maestro_assistant_convergence.py`).
- Gate complète n° 2 sur `739b1bb` : 26 157 passés, 8 rouges, tous corrigés ensuite (`a699e24`..`8595a16`) et
  revérifiés fichier par fichier. **Gate n° 3 en cours sur la tête finale** ; son résultat sera ajouté au LOG.

## 4. Ce que le Human doit vérifier (Windows, ~45 min)

Suivre `slices/05-final-e2e/RUNBOOK.md` et cocher `slices/05-final-e2e/human-validation.json` :
HV-05-00 recette machine réelle (`scripts\maestro_duplex_recette.py --create-voice --steps all`, ≈ 0,10 $),
HV-05-01 conversation Duplex réelle, HV-05-02 interruption, HV-05-03..05 voix originale de bout en bout,
HV-05-06..09 réglages, retour arrière, coût de veille, ressenti.

## 5. Risques résiduels

- **Aucun appel réel au fournisseur sur le VPS** (pas de clé) : session 1.1, `{"id": "voice_…"}` sur 1.1 et création
  de voix ne sont prouvés que par fixtures jusqu'à HV-05-00.
- **Interruption** : la réponse tardive du PA reste confiée à GPT-Live (pas d'annulation côté fournisseur) — HV-05-08.
- **Coût de veille** : en WebSocket, une séance Duplex ouverte est facturée en actif pendant le minuteur de sommeil.
- **Rendu Linux** : les tests navigateur mesurent avec des polices proches de Windows ; le produit, lui, rend plus large
  sous Linux (hors périmètre, ce produit est livré sous Windows).
- Pendant un enregistrement en cours de lecture de Variantes, les puces d'enregistrement reviennent en haut à gauche et
  couvrent le titre de Variantes (choix pour ne couvrir aucune commande).

## 6. À faire par le Human

1. Déplacer l'archive Drive `to-do` → `current` (le serveur Drive ne démarre pas sur le VPS).
2. Passer la recette Windows et dire « accepté » ou ce qui ne va pas.
3. Trancher l'Issue `Issues/barehands-calibration-two-hand-grab.md` (hors périmètre).

Après acceptation seulement : merge dans `main`, archive dans `docs/archive/tasks/`, dossier de handoff et branche
supprimés, archive Drive vers `done`.
