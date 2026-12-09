# Session du 8 décembre 2026 — reconstruction fidèle, extraits utilisateur

La transcription est fragmentée en plusieurs tours. Cette reconstruction conserve les décisions et ne prétend pas être le verbatim complet.

1. Utilisateur : « Je voudrais créer des voix customes dans Jarvis, notamment celle d'homer simpson en Français. » Priorité : faisabilité avec le moteur vocal existant.
2. L’utilisateur écarte la conversion vocale externe (fragilité si la voix source change) et la simple modification de style; s'intéresse ensuite aux identités natives. Il choisit « utilisons le mode Duplex et donc live 1.1 comme fonctionnement par défaut ».
3. Investigation : le mode assistant Symphonia force continuous_brain (D04, 27/11), pour que seul le PA produise les réponses de fond. Duplex a déjà un chemin de délégation brain_turn vers Core. L’utilisateur précise : « avoir des réponses rapides, cohérentes, en mode cerveau réflexe, mais de garder effectivement Symphonia comme agent core en fait, comme cerveau core » ; « parler en continu ... avec mon assistant personnel » ; « faudra brancher Live ... pointer vers le cerveau core derrière ».
4. Clonage par audio envisagé, puis abandonné après découverte de l'exigence de consentement. « ça va être un peu mort pour Homer Simpson », puis « du coup bah on va faire le prompt ... tu peux utiliser le skill create task du coup pour créer cette tâche ».
5. Décisions : GPT-Live 1.1, Duplex par défaut; Symphonia reste Core; Prompt-to-Voice natif sans enregistrement. Aucune demande de réplique exacte d'une voix réelle ni de contournement du consentement. Le produit doit permettre des voix custom, dont une voix adulte cartoon originale en français.

Les détails UX, choix du profil par défaut et stratégie de migration sont propositions d'implémentation, pas des décisions Humain explicites.
