# Voix originales (Prompt-to-Voice) — contrat (niveau 2) — [construit] [éprouvé sur faux]

Tâche `maestro-duplex-live11-custom-voices`, Slice 03 (décisions Human D03, PM-D3 à PM-D5). Créer une voix
originale à partir d'une **description texte**, la garder, la choisir pour GPT-Live (Duplex), l'écouter. Pas de
clonage, pas d'audio de référence, pas d'autre moteur de synthèse (D03).

Code : `jarvis/runtime/voice_profiles.py` (inventaire, validation, sélection, note d'interprétation),
`jarvis/adapters/openai_voices.py` (création chez OpenAI), `jarvis/runtime/live_voice_runtime.py` (voix ouverte par
Voice, reprise sur refus), `jarvis/runtime/voice_preview.py` (écoute), `jarvis/runtime/voice_profile_routes.py`
(routes du Control Center), `jarvis/runtime/control_center_voice_profiles.js` (écran, Slice 04). Tests :
`tests/unit/test_voice_profiles.py`, `tests/unit/test_voice_profile_routes.py`, `tests/unit/test_voice_profiles_app.py`,
`tests/unit/test_control_center_voice_profiles_js.py` (rendu), `tests/unit/test_voice_profiles_settings_browser.py`
(parcours dans Chrome). Guide d'usage : § 10.

## 1. Fournisseur (relu le 2026-12-08)

- Création : `POST /v1/audio/voices`, JSON `{"type": "prompt", "name", "prompt": <description>, "model": "auto",
  "script_hint"?: <≤ 2 000 caractères>}` → `{"object": "audio.voice", "id": "voice_…", "name", "created_at",
  "type": "prompt", "prompt"}`. Le champ de description s'appelle **`prompt`**. Aucun audio n'est envoyé ni reçu.
- Chaque appel crée une **nouvelle** voix ; **100 voix prompt par organisation** ; création **gratuite**.
- **Aucune API documentée pour lister, lire, supprimer ni pré-écouter une voix.** L'inventaire local est la seule
  mémoire des voix créées.
- La création n'est **pas compatible ZDR** (une organisation en Zero Data Retention la verra refusée) ; les sessions
  GPT-Live, elles, restent éligibles ZDR.
- Une voix prompt ne marche **qu'avec GPT-Live** (ni Realtime, ni TTS, ni Chat Completions). Dans la session :
  `audio.output.voice` vaut un nom intégré ou `{"id": "voice_…"}` (1 à 128 caractères), fixé au démarrage :
  **changer de voix = ouvrir une nouvelle session**. Le guide demande de remettre la description dans les
  instructions de session pour l'interprétation.
- Écouter une voix, c'est une session GPT-Live ordinaire : **facturée à la minute active** (0,05 $/min pour
  gpt-live-1.1 au 2026-12-08).

## 2. Usage responsable (affiché par la page, rappelé par `GET /api/voices`)

Voix **adultes et originales** seulement : pas d'imitation d'une personne réelle, d'une personnalité publique ni d'un
personnage de fiction. La voix est **synthétique** et doit être présentée comme telle (`synthetic: true` dans l'API ;
la note d'interprétation demande au modèle de le dire si on le lui demande). Aucune liste de noms n'est tenue ici :
ce serait fragile ; la règle est dite à la personne et la modération du fournisseur fait le reste.

Exemple documenté (placeholder de la page, jamais créé ni choisi d'office) : `voice_profiles.DEMO_VOICE_DESCRIPTION`
— « Voix masculine adulte originale, francophone de France, médium-grave, ronde, légèrement nasale, chaleureuse,
comique et expressive, débit naturel, intonations souples, articulation claire ; registre de comédie animée, sans
imitation d'une personne ou d'un personnage identifiable. »

## 3. Stockage : `control-center-settings.json`

**Mode assistant Symphonia : ces clés ne sont plus sur le PC (§ 3.1). Ce qui suit vaut pour le mode local.**

Fichier JSON des réglages (aucune base SQLite : pas de migration). Trois clés de premier niveau, toutes facultatives
— un ancien fichier sans elles se lit exactement comme avant :

| Clé | Forme | Rôle |
| --- | --- | --- |
| `custom_voices` | liste de `{id, name, prompt, created_at, provider: "openai", model?, script_hint?}` | inventaire ; `prompt` = description envoyée à OpenAI ; `created_at` = secondes Unix du fournisseur (heure locale si absente) ; `model` seulement si le fournisseur le rend. Une entrée illisible (éditée à la main) est ignorée, jamais réécrite. **Jamais une clé.** |
| `live_voice` | nom intégré ou `voice_…` de l'inventaire | voix des sessions GPT-Live (Duplex) ; absente = voix partagée |
| `live_voice_previous` | idem | sélection d'avant la dernière : voix de reprise si la nouvelle est refusée |

Bornes de validation (`parse_creation_request`) : nom 1-64 caractères ; description 20-1 000 caractères (moins ne
décrit pas un timbre ; plus pèserait dans la borne de 16 384 octets des instructions Live qu'elle partage avec les
règles de Maestro ; le fournisseur ne documente pas sa propre borne, un refus de sa part reste un 422 nommé) ;
`script_hint` facultatif, ≤ 2 000 caractères (borne fournisseur), vide = absent. Espaces et retours à la ligne
ramenés à un espace ; caractères de contrôle refusés.

### 3.1 Mode assistant : l'identité de Maestro est détenue par Symphonia

L'identité (règles, amorce, ajout de la personne, voix choisie, voix de reprise, voix originales) appartient à
Symphonia. Le PC n'en garde aucune copie et le dépôt n'en embarque aucune. Contrat des routes : dépôt Symphonia,
`docs/concepts/maestro-identity.md`.

| Qui | Quoi | Code |
| --- | --- | --- |
| Core (seul à tenir le cookie) | reprise, `GET`/`PUT /api/maestro/identity`, relais local `GET`/`PUT /v1/maestro/identity` | `adapters/symphonia_identity.py`, `protocol/maestro_identity_routes.py` |
| Voice | relit l'identité à chaque séance ; instructions, voix et voix de reprise viennent du serveur | `runtime/maestro_identity_client.py`, `runtime/live_frontend_session.py` |
| Control Center | mêmes contrôles (voix, voix originales, instructions de la voix), lus et écrits dans Symphonia | `runtime/voice_profile_routes.py`, `runtime/brain_config.py` |

- **Nouvelle séance.** Un changement de voix ou d'ajout s'applique à la prochaine séance vocale ; la Voix n'est pas
  redémarrée pour cela.
- **Création de voix.** Jarvis appelle toujours OpenAI avec sa clé, puis range le profil dans Symphonia
  (`PUT custom_voices`). Identité illisible : refus avant tout appel. Écriture refusée après création : 502
  `voice_profile_not_saved`, l'identifiant `voice_…` est donné.
- **Symphonia injoignable ou refus.** « L'identité de Maestro dans Symphonia n'est pas disponible pour le moment. … »
  avec le code (`maestro_identity_unreachable`, `…_forbidden`, `…_unsupported` pour un serveur trop ancien…). Sans
  identité, aucune séance vocale ne s'ouvre. Une identité déjà lue sert tant que le processus Voice vit, jamais
  au-delà ; aucun prompt de secours n'est embarqué.
- **Note d'interprétation** (§ 6) : composée par le serveur dans `session.instructions`. La voix de reprise reçoit
  `session.fallback_instructions` (sans note). Serveur plus ancien, sans ce champ : Jarvis coupe la note à sa tête et
  journalise `voice.identity.fallback_instructions_absent`.
- **Ouverture** : texte et cadre viennent de `identity.opening`. Core lit le texte à l'accueil dit par la voix (identité
  illisible : rien n'est dit, `greeting_failed` au journal) ; Voice pose le cadre sur GPT-Live. Le complément
  d'accueil est cadré par `identity.opening.recap_frame` ; absent (serveur plus ancien), rien n'est dit après
  l'accueil (`recap_frame_absent_from_identity`).

**Reprise des valeurs du PC** (`runtime/maestro_identity_local.py`), à la connexion de Core, avant toute écriture :

1. `GET` : si Symphonia ne détient encore rien (`held: false`), `POST …/import` avec `live_voice` (à défaut, la voix
   partagée réellement utilisée), `live_voice_previous`, `custom_voices` et l'ajout effectif `live.duplex.addition`.
2. Après un 201, ou si Symphonia détient déjà (`held: true` ou 409 `maestro_identity_already_held`) : les valeurs
   locales sont copiées dans `maestro-identity-backup-<horodatage>.json` (dossier d'exécution, à côté des réglages),
   relues, puis retirées des réglages et des surcharges de prompts.
3. Reprise refusée ou impossible : rien n'est retiré, l'erreur est affichée dans le bloc voix (`migration_error`),
   aucune écriture ne part, et la reprise est retentée à la lecture suivante.

Le **premier poste connecté** donne son identité ; les postes suivants gardent seulement leur sauvegarde. Revenir en
mode local : les valeurs reprises sont dans la sauvegarde, pas dans les réglages.

## 4. Le champ de voix : une sélection Live séparée de la voix partagée

Avant cette tâche, Duplex reprenait la voix de la pile Realtime (`voice_stack_settings.openai_realtime.voice`,
miroir plat `realtime_voice`, mise en minuscules). Cette voix sert aussi à `continuous_brain` (le retour arrière du
mode assistant), Simple et Front Brain, qui passent par l'API Realtime : **un `voice_…` y serait refusé**.

Choix : une **sélection Live distincte** (`live_voice`), lue par Duplex seulement.

- Duplex : `live_voice` si elle est valide, sinon la voix partagée (comportement d'avant, inchangé).
- Toute autre composition : la voix partagée, toujours. Son validateur n'accepte que les noms intégrés
  (`voice_stack.coerce`, `realtime_voice` de `POST /api/settings`) : un `voice_…` n'y entre pas, il n'atteint donc
  jamais Realtime. Pas de dégradation cachée : `GET /api/voices` dit `custom_voices_usable: false` et pourquoi.
- Les identifiants `voice_…` ne sont **jamais mis en minuscules** ; les noms intégrés sont normalisés.
- Une sélection devenue invalide (profil retiré à la main) : Voice prend la voix partagée et le dit (journal
  `voice.live_voice.unknown`, `selection.problem: "live_voice_unknown"`).

Alternative écartée : accepter un `voice_…` dans le champ partagé et le remplacer par une voix intégrée hors
Duplex. Elle aurait fait du champ partagé une valeur tantôt vraie tantôt fausse selon la composition, et chaque
lecteur (barre d'état, miroir plat, graphe) aurait dû connaître l'exception.

## 5. Bascule : changer de voix rouvre la session (PM-D4)

- `VoiceComposition.live_voice` porte la sélection explicite en Duplex, et `configuration_id` l'inclut **seulement
  quand elle existe** : sans sélection, l'identité publiée est exactement celle d'avant (aucune bascule à la mise à
  jour) ; une sélection qui change demande **une** bascule par `voice_switch.plan_voice_switch` ; réécrire la même
  ou ajouter une voix à l'inventaire n'en demande aucune. Hors Duplex, la sélection n'entre pas dans l'identité.
  Conséquence assumée : passer de « aucune sélection » à une sélection de la même voix que la voix partagée rouvre
  la session une fois. Limite connue (inchangée) : changer la voix partagée en Duplex sans sélection Live ne rouvre
  pas la session ; la page choisit une voix Live explicite (Slice 04).
- La Voix qui redémarre lit la nouvelle sélection, garde le même Core et la même conversation PA (Slice 02).
- Refus à l'ouverture (`live_voice_runtime.LiveVoiceRuntime`) : si le fournisseur refuse la session (erreur
  fournisseur ou fermeture avant `session.started`, codes `voice_provider_failed` / `voice_close_unconfirmed`),
  la session est rouverte aussitôt avec la voix de reprise (`live_voice_previous` valide, sinon la voix partagée) ;
  journal `voice.live_voice.refused` (niveau `error`) ; `.live_voice_status` publie `selected`, `effective`,
  `refused {voice, kind, code, at}` ; la voix refusée n'est pas retentée par ce processus. Un délai dépassé ou une
  panne réseau ne sont pas imputés à la voix : ils remontent tels quels. L'adaptateur ne fait plus attendre
  `start` jusqu'au délai quand le fournisseur refuse avant `session.started` : il rend l'échec avec son code.
  La sélection enregistrée n'est pas réécrite par Voice : la page lit `runtime.refused` et le dit.

## 6. Note d'interprétation (PM-D5)

Pour une voix originale, la description est ajoutée **après** les règles de session (Maestro ou JARVIS), dans un
bloc délimité (`--- Interprétation vocale … ---` / `--- Fin de l'interprétation vocale ---`) qui dit qu'il ne règle
que le timbre, le débit et le jeu et que les règles l'emportent. La description est ramenée sur une ligne (elle ne
peut pas fermer le bloc). Si règles + note dépassent 16 384 octets, **la note** est raccourcie (`…`), jamais les
règles ; si les règles seules n'y tiennent pas, la note est omise et l'adaptateur refuse comme avant. Preuve sans
contenu : `LiveFrontendSession.performance_note` `{added, note_utf8, truncated, omitted}`, journalisée dans
`voice.live_voice.applied`. Une voix intégrée n'ajoute rien.

## 7. API du Control Center

Mêmes conventions que `/api/settings` (boucle locale ; une écriture avec un `Origin` étranger est refusée). Erreur :
`{"ok": false, "error": {"code", "message", "detail", "provider_status", "provider_message"}}`, code aussi dans
l'en-tête `X-Jarvis-Error-Code`. `provider_message` est le `error.message` du fournisseur, sur une ligne, ≤ 200
caractères, toute forme de clé masquée ; un corps non JSON n'est jamais relayé.

### `GET /api/voices` → 200

```json
{
  "builtin": ["cedar", "ash", "verse", "ballad", "echo", "sage", "alloy", "marin", "coral", "shimmer"],
  "custom": [{"id": "voice_…", "name": "…", "description": "…", "script_hint": null, "created_at": 1765200000,
              "provider": "openai", "model": null}],
  "selection": {"live_voice": "voice_…" | "marin" | null, "previous": "…" | null, "shared_voice": "cedar",
                "effective": {"voice", "kind": "builtin|custom", "source": "live_voice|shared", "name"},
                "fallback": {…} | null, "problem": null | "live_voice_unknown"},
  "runtime": null | {"selected": {…}, "effective": {…}, "refused": null | {"voice", "kind", "code", "at"},
                     "problem", "updated_at", "matches_settings": true},
  "composition": {"architecture": "duplex|compatibility|simple|front_brain" | null,
                  "assistant_composition": "duplex|continuous_brain" | null, "duplex": true,
                  "custom_voices_usable": true, "reason": null | "…"},
  "synthetic": true, "responsible_use": "…",
  "limits": {"max_prompt_voices_per_organization": 100, "creation_zdr_compatible": false, "creation_billed": false,
             "listening_billed": "per_live_active_minute", "provider_list": false, "provider_delete": false,
             "name_max_chars": 64, "description_min_chars": 20, "description_max_chars": 1000,
             "script_hint_max_chars": 2000},
  "creation": {"in_progress": false, "api_key_set": true},
  "preview": {"in_progress": false, "cap_s": 15.0, "sample_text": "…"},
  "demo": {"name": "Comédie animée", "description": "…"}
}
```

`runtime` est ce que le processus Voice a réellement ouvert (`.live_voice_status`, écrit à son démarrage en Duplex
et à chaque refus) ; `matches_settings: false` = la sélection enregistrée n'est pas encore reprise (bascule en cours).

### `POST /api/voices` — créer

Corps `{"name", "description", "script_hint"?, "force"?: false}`. Ne choisit **jamais** la voix créée.

| Statut | Corps / code | Quand |
| --- | --- | --- |
| 201 | `{"ok": true, "profile": {…}, "created": true, "reused": false}` | voix créée et enregistrée |
| 200 | `{"ok": true, "profile": {…}, "created": false, "reused": true}` | même nom (casse ignorée) + description + texte d'essai déjà dans l'inventaire (sans `force`), ou double clic joint à la création en cours : **aucun nouvel appel** |
| 400 | `voice_request_invalid`, `voice_name_{invalid,too_short,too_long}`, `voice_description_{…}`, `voice_script_hint_{…}` | validation locale |
| 409 | `voice_creation_in_progress` | une autre création est en vol (une seule à la fois) |
| 503 | `voice_provider_key_missing` | aucune clé OpenAI |
| 422 | `voice_provider_invalid` | OpenAI 400 |
| 502 | `voice_provider_unauthorized` (401), `voice_provider_forbidden` (403, dont ZDR), `voice_provider_not_found` (404), `voice_provider_unavailable` (5xx), `voice_provider_refused` (autre 4xx), `voice_provider_network`, `voice_provider_malformed`, `voice_creation_failed` | refus ou panne fournisseur |
| 409 | `voice_provider_conflict` | OpenAI 409 |
| 429 | `voice_provider_rate_limited` | OpenAI 429 (quota, débit ou limite de 100) |
| 504 | `voice_provider_timeout` | pas de réponse à temps (30 s) |
| 500 | `voice_profile_not_saved` (`detail` = l'id créé) | voix créée chez OpenAI mais réglages non écrits |

La création appartient aux routes, pas à la requête : un navigateur qui part pendant l'appel n'empêche ni l'appel ni
l'enregistrement.

### Choisir : `POST /api/settings` `{"live_voice": "<nom intégré | voice_… | \"\">"}`

`""` revient à la voix partagée. Validé contre les voix intégrées et l'inventaire : 400 avec l'en-tête
`X-Jarvis-Error-Code` `live_voice_invalid` (forme) ou `live_voice_unknown` (absente de l'inventaire), rien n'est
écrit. Accepté quelle que soit la composition (elle ne s'applique qu'en Duplex). La réponse est le bloc des réglages
(`voice.live_voice`, `voice.switch`) ; la bascule passe par la règle unique `plan_voice_switch`. Pourquoi pas une
route dédiée : la validation atomique des réglages, le verrou du mode assistant et la règle de bascule vivent déjà
dans `POST /api/settings` ; les dupliquer créerait un second chemin d'écriture.

### `DELETE /api/voices/{voice_id}` — retirer localement

200 `{"ok": true, "removed": {…}, "provider_voice_kept": true, "message": "…"}` ; 404 `voice_profile_unknown` ;
409 `voice_profile_selected` (choisir une autre voix d'abord). **La voix reste chez OpenAI** (aucune API de
suppression) et compte toujours dans la limite de 100. Retirer la voix de reprise efface `live_voice_previous`.

### `POST /api/voices/{voice}/preview` — écouter

`{voice}` = nom intégré ou `voice_…` de l'inventaire. 200 `audio/wav` (PCM16 mono 24 kHz), en-têtes
`X-Jarvis-Preview-Seconds`, `X-Jarvis-Preview-Stop` (`quiet` | `cap` | `ended`), `Cache-Control: no-store`.

| Statut | Code | Quand |
| --- | --- | --- |
| 400 | `live_voice_invalid` | référence mal formée |
| 404 | `voice_profile_unknown` | `voice_…` absent de l'inventaire |
| 409 | `voice_preview_in_progress` | une écoute est déjà en cours (une à la fois) |
| 409 | `voice_preview_busy` (`detail` : `voice_listening`, `voice_speaking`, `voice_thinking`, `voice_waiting`, `live_session_open`) | la Voix de Maestro écoute, parle, ou a une session GPT-Live ouverte : deux sorties audio, et son micro entendrait l'écoute |
| 503 | `voice_provider_key_missing` | aucune clé OpenAI |
| 502 | `voice_preview_refused` | OpenAI refuse ou ferme la session avant de l'ouvrir (voix supprimée, inaccessible) |
| 502 | `voice_preview_network`, `voice_preview_failed`, `voice_preview_silent` | connexion, accusé refusé ou session interrompue, voix muette jusqu'au plafond |
| 504 | `voice_preview_timeout` | ouverture, accusé ou écoute entière (45 s) hors délai |

Limite de la règle d'occupation : elle lit l'état publié par Voice (battement, `.voice_state`) et le registre Live
de Core. Une session Realtime (`continuous_brain`) affichée en veille (`sleep`) garde son micro ouvert sans être
comptée occupée ; Maestro ne doit pas être actif pendant une écoute (recette, étape 4).

Mécanisme (`voice_preview.render_preview`) : l'adaptateur canonique `OpenAILiveFrontend` ouvre gpt-live-1.1 avec
la voix (`{"id"}` ou nom) et des instructions courtes (« dis le texte tel quel ») suivies de la même note
d'interprétation qu'en Duplex ; la phrase neutre `PREVIEW_SAMPLE_TEXT` part en `session.commentary.append` avec
`delegation_id: null` (le chemin déjà employé pour les annonces du PA) ; les blocs `session.output_audio.delta`
sont collectés à partir de la première parole non silencieuse, jusqu'à 1,2 s sans parole ni transcript, ou 15 s au
plus ; `session.close` est envoyé et `session.closed` attendu (5 s) dans tous les cas, même si le navigateur part.
Journal : `voice.preview.started`, puis `voice.preview.completed` (`audio_s`, `wall_s`, `billed_s` = secondes
facturées du compte final du fournisseur, `stop_reason`, `closed`) ou `voice.preview.failed` (code). L'écoute n'est
pas déclarée au registre Live de Core : courte, bornée, fermée dans un `finally`, sa durée est au journal.

**Non prouvé sur le vrai fil** (pas de clé sur le VPS) : qu'un `commentary.append` hors délégation fasse parler le
modèle sans audio d'entrée ; que gpt-live-1.1 accepte `{"id"}` ; la forme exacte du refus d'une voix inconnue
(`error` ou fermeture) ; la paraphrase éventuelle du texte d'essai.

## 8. Journal

`voice.profile.{creating,created,reused,rejected,failed,not_saved,removed}`,
`voice.preview.{started,completed,refused,failed}`, `voice.live_voice.{applied,refused,unknown,status_write_failed}`,
`voice.settings.rejected` (sélection refusée). Aucun ne porte de clé ; la description n'est pas journalisée (sa
longueur seulement).

## 9. Recette réelle (PC Windows du Human, seul poste avec une clé)

Prérequis : clé OpenAI d'un projet **hors ZDR** ayant accès à GPT-Live et aux voix ; Maestro à jour sur la branche ;
Voice en veille pendant les écoutes.

Machine d'abord : `scripts/maestro_duplex_recette.py --create-voice --steps all` (ou `--voice-id voice_…`) prouve
sans la page l'écho du modèle 1.1, `{"id"}` + note sur 1.1, l'écoute sans audio d'entrée, la délégation découpée et la
forme d'un refus de voix ; la création n'a lieu qu'une fois (inventaire du bac à sable). Rapport JSON + Markdown sans
clé. Puis, à la main :

1. `GET /api/voices` (ou la page, Slice 04) : `api_key_set: true`, `composition.duplex: true`.
2. Créer avec la description d'exemple : 201, un `voice_…` ; un second envoi identique rend 200 `reused` sans appel
   (vérifier dans le tableau de bord OpenAI qu'une seule voix existe).
3. Écouter cette voix : un WAV qui se lit ; journal `voice.preview.completed` avec `billed_s` ; tester aussi deux ou
   trois descriptions proches et garder le meilleur identifiant.
4. Pendant que Maestro parle : l'écoute répond 409 `voice_preview_busy`.
5. Choisir la voix (`POST /api/settings {"live_voice": "voice_…"}`) : une bascule de Voice ; Maestro parle avec la
   nouvelle voix, garde la même conversation PA ; journal `voice.live_voice.applied` (`performance_note.added`).
6. Choisir un `voice_…` supprimé ou d'une autre organisation (éditer `custom_voices` à la main) : la session rouvre
   avec la voix précédente, `voice.live_voice.refused` au journal, `runtime.refused` dans `GET /api/voices`.
7. Revenir à `continuous_brain` (mode assistant) : la voix partagée intégrée est utilisée, aucune erreur Realtime.
8. Vérifier que le fichier `control-center-settings.json` et le journal ne contiennent aucune clé.

## 10. Guide d'usage : l'écran « Voix de Maestro » (Slice 04) — [construit] [éprouvé sur faux]

Où : **Réglages › Personnalisation › Voix & transcription**, en tête de la section (module
`control_center_voice_profiles.js`, monté par `mountVoiceProfiles` de `control_center.html`). Chaque action de ce bloc
est enregistrée tout de suite ; le pied « Enregistrer » ne concerne que les réglages en dessous. Après chaque action la
page relit `GET /api/voices` : elle ne montre jamais un état qu'elle a supposé.

**Composition (mode assistant seulement).** Tout en haut du bloc, « Composition de la voix » : Duplex GPT-Live (par
défaut) ou Continu (retour arrière), en un clic, enregistré tout de suite (`POST /api/settings
{"assistant_voice_composition"}`) ; la bascule de Voix se dit. Même contrôle que dans Avancé › Architecture &
compatibilité (`JarvisVoiceProfiles.createComposition`) ; détail : `docs/symphonia-assistant-mode.md` § 5 bis,
« Retour arrière ».

**Lire l'état.** Sous la composition, trois faits : *Voix choisie* (ou *Voix utilisée* quand aucun choix GPT-Live n'est enregistré :
c'est la voix partagée), *Origine du choix*, *Voix en service* (ce que la Voix a réellement ouvert, `runtime`). Les
écarts se disent en clair :

| Ce qui s'affiche | Ce que ça veut dire | Que faire |
| --- | --- | --- |
| « OpenAI a refusé la voix « X ». Maestro parle avec la voix précédente, « Y ». » | `runtime.refused` : la séance a été rouverte avec la voix de reprise (§ 5) | choisir une autre voix ; une voix supprimée chez OpenAI ou d'une autre organisation ne reviendra pas |
| « Votre choix s'appliquera au prochain démarrage de la voix. » | `runtime.matches_settings: false` : la bascule n'est pas encore faite | rien, ou mettre Maestro en veille puis le réveiller |
| « Voix originales inactives avec la composition actuelle » + la raison du serveur | `composition.custom_voices_usable: false` (retour arrière `continuous_brain`, Simple, Front Brain : OpenAI Realtime) | repasser en Duplex GPT-Live (mode assistant : « Composition de la voix », en tête de ce bloc) ; le choix est gardé |
| « La voix enregistrée n'est plus dans la liste » | `selection.problem: live_voice_unknown` (inventaire édité à la main) | choisir une voix de la liste |

**Choisir.** « Utiliser cette voix » sur une ligne : `POST /api/settings {"live_voice": "<voix>"}`, toujours une valeur
explicite (une voix intégrée aussi). La ligne choisie porte « Voix choisie » ; la page dit ensuite si la Voix redémarre
(`voice.switch.pending`) ou si le choix s'appliquera plus tard. Les voix intégrées d'OpenAI sont derrière la
divulgation « Voix intégrées d'OpenAI » (ouverte d'office s'il n'existe aucune voix originale).

**Créer.** « Créer une voix originale » ouvre le formulaire : nom (64 caractères au plus), description (20 à 1 000
caractères ; « Partir de l'exemple » remplit la description de démonstration, jamais pré-remplie d'office), texte
d'essai facultatif derrière sa divulgation. La règle d'usage responsable (`responsible_use`) et les faits (création
gratuite, écoute facturée à la minute active, création incompatible ZDR, 100 voix par organisation, aucune suppression
chez OpenAI) sont dans le formulaire. « Créer la voix » est l'unique action : figé pendant l'appel (et pendant une
création lancée d'une autre fenêtre, `creation.in_progress`), l'attente se dit et se compte, échéance de la page 45 s.
La voix créée **n'est pas choisie** : le focus va sur son « Utiliser cette voix ». Une demande identique rend « Cette
voix existait déjà » sans nouvel appel (`reused: true`).

**Écouter.** « Écouter » : une courte séance GPT-Live **facturée** ; l'extrait WAV se lit dans la page, sous la ligne,
avec sa durée (`X-Jarvis-Preview-Seconds`, durée de l'extrait ; les secondes facturées par OpenAI sont au journal,
`voice.preview.completed.billed_s`). Une écoute à la fois ; échéance de la page 60 s.

**Retirer.** « Retirer » (voix originales seulement) demande une confirmation sur place qui rappelle que la voix
**existe toujours chez OpenAI et compte toujours dans la limite de 100**. La voix choisie ne se retire pas (409) :
en choisir une autre d'abord.

**Erreurs.** La région d'erreur (`role="alert"`, collée en haut quand la page a défilé) montre le message du serveur
(la cause réelle), puis un fait par ligne : état de Maestro, statut et message d'OpenAI, que faire, code. Une phrase de
repli existe pour chaque code du § 7 si le serveur n'envoie pas de texte (`MESSAGES` du module).

| Code | Que faire |
| --- | --- |
| `voice_provider_key_missing` (503) | ajouter une clé OpenAI : lien « Ouvrir Réglages › Connexions » dans l'erreur (et avertissement dans le formulaire avant d'envoyer) |
| `voice_provider_unauthorized` / `_forbidden` | vérifier la clé ; le projet doit avoir accès aux voix GPT-Live et ne pas être en Zero Data Retention |
| `voice_provider_rate_limited` | réessayer plus tard ; à 100 voix l'organisation ne peut plus en créer |
| `voice_provider_invalid` | reformuler la description (adulte, originale, aucun nom de personne ni de personnage) |
| `voice_profile_not_saved` | noter l'identifiant affiché : la voix existe chez OpenAI, aucune API ne la retrouvera |
| `voice_preview_busy` | mettre Maestro en veille, puis réécouter (l'état de Maestro est affiché) |
| `voice_profile_selected` | choisir une autre voix avant de retirer celle-ci |
| pas de réponse de la page (`page_timeout`) | « Relire l'état » avant de recommencer : l'action a pu aboutir côté serveur |

**Migration.** Un ancien fichier de réglages (sans `custom_voices` ni `live_voice`) s'affiche tel quel : *Voix
utilisée* = la voix partagée, aucune voix originale, voix intégrées ouvertes. Rien n'est écrit tant que la personne ne
choisit pas une voix ; Duplex garde donc sa voix d'avant.

**Accessibilité.** Deux régions vivantes posées une fois par montage (`role="status"` pour l'attente et les succès,
le compteur de secondes hors annonce ; `role="alert"` pour les erreurs) ; boutons nommés par leur voix (« Utiliser la
voix Narratrice calme », « Écouter Narratrice calme ») ; la ligne choisie porte `aria-current` ; le focus revient
toujours sur une commande utile après une action (jamais sur `body`) ; champs liés à leurs aides et à leur erreur
(`aria-describedby`, `aria-invalid`) ; aucun texte tronqué, descriptions entières.

