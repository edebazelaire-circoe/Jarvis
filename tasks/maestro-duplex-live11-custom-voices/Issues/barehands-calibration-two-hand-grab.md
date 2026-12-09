# Calibrage Bare Hands : la saisie à deux mains passe la sous-étape 6B

Découvert le 2026-12-09 pendant la remise à zéro des tests rouges hérités de `main` (hors périmètre de cette tâche).

La fenêtre d'entraînement du calibrage hérite de la règle du 25/09 « deux mains saisissent une fenêtre » : deux mains
écartées peuvent donc valider la sous-étape 6B (redimensionner). Rapprochées, elles déplacent seulement la fenêtre et
6B ne passe pas, mais le message affiché est « La fenêtre n'a pas bougé » alors qu'elle a bougé.

Décision Human attendue : le calibrage doit-il refuser la saisie à deux mains ? Et le message du cas « rapprochées »
doit être corrigé dans tous les cas. Tests concernés : `tests/unit/test_barehands_interaction_js.py` (attentes mises à
jour au comportement actuel, commit `4a28f15`).
