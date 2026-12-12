# Annonces en prose du PA (`delegated_mission_report`) — compatibilité

**Introduit comme compatibilité :** tâche `maestro-brains-v1`, Slice 03 (2026-12-09), décision PM-D2. Contrat :
Symphonia `docs/concepts/maestro-interface.md` § 6.5 (l'annonce) et `docs/concepts/maestro-brains.md` § 4 (le repli
`legacy_announcements` du rôle Speech) ; face client : [maestro-brains.md](../maestro-brains.md) § Pont Voice / Speech.

## Ce qui reste accepté

Une annonce `delegated_mission_report` (ou de genre inconnu, sans `publication`) remise par le long-poll est dite
**telle quelle**, comme avant la Slice 03 : `SymphoniaPersonalAssistantBrainBackend._legacy_report_notices` en fait une
parole `result` (sans `work_id`, sans emplacement), qui attend la fin d'un tour en vol puis passe par l'ordonnanceur
de la voix. C'est la seule voie où un texte rédigé par le backend est le script de Voice hors `verbatim`.

Test : `tests/unit/test_symphonia_brain_backend.py::test_an_announcement_from_the_long_poll_becomes_one_spoken_result_notice`
(et les trois tests qui le suivent).

## Pourquoi

Symphonia ne produit cette prose que quand le rôle Speech n'est **pas** lié (repli `legacy_announcements`) : sans
elle, une personne sans Speech Brain n'entendrait plus jamais la fin d'une mission. Quand Speech est lié, Symphonia
n'en produit plus (Slice 04) et seules les publications arrivent.

## Condition de retrait (révisée par la Slice 07 de `maestro-speech-owns-voice`)

Cette voie **n'est plus provisoire** : c'est le repli décidé par le Human (L7, « Speech pour tout », 2026-12-10) quand
Speech n'est pas `bound` (`unbound`, `disabled`, `unavailable`). La Slice 07 a prouvé la voie de Speech (banc réel, voir
`docs/maestro-brains.md` § Speech pour tout) **et** que la prose n'est plus produite Speech liée (preuve Symphonia :
`routes/assistant.py::_announce_wake_turn` n'est appelée que Speech non liée ; Jarvis : `_settle_success` n'émet plus
de `SPEECH` avec `speech_owned`). Elle ne se retire donc **qu'avec** le repli : le jour où le Human décide qu'une
personne sans Speech Brain n'entend plus rien d'une mission, supprimer `_legacy_report_notices`, la file
`SymphoniaConnection._announcements` et ce document.
