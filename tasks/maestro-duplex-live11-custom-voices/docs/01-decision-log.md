# Décisions

- D01 — Humain : GPT-Live 1.1 et Duplex comme comportement par défaut du mode assistant Maestro.
- D02 — Humain : cerveau réflexe rapide et cohérent, PA Symphonia seul Core métier; conversation continue.
- D03 — Humain : Prompt-to-Voice par texte; le clonage audio est abandonné. Aucun contournement du consentement.
- D04 historique (27/11/2026) — un seul cerveau de fond, compatibilité continuous_brain forcée, délégation locale fermée. La décision D02 autorise les réponses réflexes; modifier la mise en œuvre et la formulation de D04, préserver son invariant métier. Ne pas rouvrir un agent local.
- P01 (proposition) — réutiliser les paramètres de voix existants, catalogue minimal de voix intégrées et custom persistées, création/écoute/sélection depuis les réglages. Pas d'imposition d'une voix cartoon à tous les utilisateurs; le choix du profil appartient à l'utilisateur.
- P02 — garder le transport existant dans le premier lot s'il supporte 1.1; WebRTC/standby à mesurer mais hors refonte obligatoire. Dégradations explicites plutôt qu'un fallback silencieux.
- P03 — reprendre la conversation Core lors d'une nouvelle session de voix, empêcher les sorties tardives et les répétitions. Pas de promesse de continuité parfaite avant essai.
- O01 — accès réel API (clé de projet, permissions, quota, ZDR), schémas exacts, latence et qualité du timbre français non validés sur un compte réel. PM doit résoudre ou isoler les blockers. Le guide public confirme la disponibilité générale de Prompt-to-Voice, pas les droits de cette clé.
- O02 — source de vérité des transcripts réflexes et ingestion dans Symphonia à définir selon le contrat en vigueur; changement serveur seulement si nécessaire et approuvé. UI et nom du premier profil restent provisoires.
