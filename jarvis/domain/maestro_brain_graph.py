"""Le graphe d'architecture en mode assistant : les cerveaux de Symphonia sur les nœuds de Maestro.

Tâche `maestro-brains-v1`, Slice 06 (`docs/architecture-graph.md` § 8, `docs/brain-config.md` § 7). Domaine pur : aucune
E/S. Symphonia est la source de vérité des rôles (contrat Symphonia `docs/concepts/maestro-brains.md`) ; ce module ne
décide rien, il **traduit** la lecture `GET /api/maestro/brains` pour le graphe et la fenêtre du cerveau :

- quel nœud est quel rôle (`ROLE_OF_NODE`, l'inverse de `MAESTRO_GRAPH_IDS` : Speech **prend la place** de `luna`,
  Task est `core`, UI est `tool_brain`) ;
- l'état d'un nœud et ses mots (`overlay_brains`) : `bound` → actif, `unbound` / `disabled` → inactif,
  `unavailable` → indisponible, avec la raison du serveur en clair (`DEGRADED_WORDS`) et ce qui se passe à la place
  (`FALLBACK_WORDS`) ;
- les liaisons que les rôles portent (`ASSISTANT_LINKS`), allumées par l'état du rôle, jamais par une règle d'ici ;
- l'élément du graphe qu'une étape d'activité a traversé (`activity_targets`), pour les pulsations.

Aucune règle d'éligibilité ici : la liste des agents est celle que Symphonia sert (`eligible_agents`), ses refus
remontent tels quels (`REFUSAL_WORDS` ne fait que dire un code connu en français quand le fil n'a pas gardé la phrase).
`ROLE_SETTING_INPUTS` ne décrit que la forme des champs (bornes du contrat § 3.3) pour dessiner un contrôle : Symphonia
revalide chaque écriture (`brain_update_invalid`).
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from typing import Any

from jarvis.domain.maestro_brains import MAESTRO_GRAPH_IDS, SPEECH_DEADLINE, BrainActivity, BrainBinding, BrainsSnapshot

#: Nœud du graphe → rôle Symphonia (l'inverse du fil, jamais une seconde table).
ROLE_OF_NODE: Mapping[str, str] = {node: role for role, node in MAESTRO_GRAPH_IDS.items()}
#: Rôles que la personne lie à un agent de Symphonia depuis Maestro (Voice est la configuration de Maestro).
CONFIGURABLE_ROLES = ("speech", "task", "ui")
#: Rôles qu'on allume ou éteint (Task est toujours actif : il n'y a pas de Maestro sans assistant personnel).
SWITCHABLE_ROLES = ("speech", "ui")

#: Libellés des nœuds en mode assistant (décision H3 de la tâche).
ROLE_LABELS: Mapping[str, str] = {"speech": "Speech Brain", "task": "Task Brain · PA", "ui": "UI Brain"}

#: Les liaisons portées par les rôles de Symphonia en mode assistant, **gouvernées** par l'activation du rôle (fenêtre
#: du cerveau) : `enabled` = le rôle tourne (`bound`) selon la dernière lecture.
#: Task → Speech : ses comptes rendus (`assistant.task.reported.v1` : fin de tour, avancement, tour direct) ; Speech →
#: Task : ses interrogations (`ask_task`) et, dans le même fil, la réponse qui revient (tâche
#: `maestro-speech-owns-voice`, Slice 06, L5).
LINK_TASK_REPORTS = "core.reports->luna.reports"
LINK_SPEECH_QUERIES = "luna.queries->core.queries"
#: Speech → Voice : le briefing (contexte discret, jamais dit) ET la parole (`speak`). C'est UNE arête de Speech : le
#: relais par Core (long-poll des publications, `brain.context.requested`, `brain.speech.requested`) est un détail
#: d'implémentation, jamais dessiné comme une arête de Task.
LINK_SPEECH_VOICE = "luna.speech->voice.speech_in"
LINK_UI_REQUESTS = "core.ui_requests->tool_brain.requests"
#: Pont Voice / Speech de la Slice 03 (`jarvis/domain/speech_bridge.py`) : Voice → Speech, ce que Voice a réellement dit
#: et entendu (`POST …/observations`, envoyé seulement tant que Speech est lié : gouvernée comme les autres).
LINK_VOICE_OBSERVATIONS = "voice.observations->luna.observations"
#: Repli (L7) : la parole historique de Core vers Voice, les annonces du PA dites telles quelles. Elle n'est dessinée
#: QUE quand Speech ne tourne pas ; Speech lié, elle devient l'arête normale « réponse directe » (F2, plus un repli).
LINK_CORE_SPEECH = "core.speech->voice.speech_in"
#: Même liaison, Speech lié : la réponse directe du PA, dite tout de suite par la voix (étiquette de l'arête normale).
DIRECT_ANSWER_LABEL = "réponse directe"
ASSISTANT_LINKS: Mapping[str, str] = {LINK_TASK_REPORTS: "speech", LINK_SPEECH_QUERIES: "speech",
                                      LINK_SPEECH_VOICE: "speech", LINK_VOICE_OBSERVATIONS: "speech",
                                      LINK_UI_REQUESTS: "ui"}
#: Mots courts de chaque arête (une étiquette, jamais une phrase) : ce que l'arête porte, dans le graphe.
LINK_LABELS: Mapping[str, str] = {
    LINK_TASK_REPORTS: "comptes rendus", LINK_SPEECH_QUERIES: "interrogation · réponse",
    LINK_SPEECH_VOICE: "briefing · parole", LINK_VOICE_OBSERVATIONS: "observations",
    LINK_UI_REQUESTS: "affichage", LINK_CORE_SPEECH: "repli · parole directe",
}
#: Liaisons qui n'existent qu'avec le pont de la Slice 03 : sans lui, Maestro REFUSE les publications de Speech
#: (`docs/maestro-brains.md` § Compatibilité) et n'envoie aucune observation ; elles ne sont alors pas projetées.
BRIDGE_LINKS = frozenset({LINK_SPEECH_VOICE, LINK_VOICE_OBSERVATIONS})


#: Déclencheurs d'une activité qui passe par l'arête d'interrogation (la requête de Speech, `speech.ask_task`).
QUERY_TRIGGERS = frozenset({"ask_task", "speech_query", "task_query"})


def speech_bridge_built() -> bool:
    """Le pont Voice / Speech (Slice 03) est-il dans ce Maestro ? Sonde du module qui le porte, pas un drapeau à tenir :
    vrai dès que la branche de la Slice 03 est intégrée."""

    from importlib.util import find_spec

    return find_spec("jarvis.domain.speech_bridge") is not None

STATE_WORDS: Mapping[str, str] = {
    "bound": "lié", "unbound": "aucun agent lié", "disabled": "désactivé", "unavailable": "indisponible",
    "client_owned": "réglé dans Maestro",
}
#: `degraded_reason` (contrat § 3.1 et § 3.6) → ce que la personne lit. Un code inconnu de cette table s'affiche tel quel.
DEGRADED_WORDS: Mapping[str, str] = {
    "agent_not_found": "L’agent lié n’existe plus dans Symphonia.",
    "agent_disabled": "L’agent lié est désactivé dans Symphonia.",
    "agent_identity_changed": "L’agent lié a changé d’identité : liez-le à nouveau.",
    "role_unreadable": "Le réglage de ce rôle est illisible dans Symphonia (cause dans le journal des erreurs).",
    "subscriptions_unmaterialized": "Ses abonnements d’événements n’ont pas pu être créés : il peut ne pas se réveiller.",
    "events_module_missing": "L’agent n’a pas le module « events » : il ne recevrait aucun événement.",
    "speech_module_missing": "L’agent n’a pas le module « maestro_speech » : il ne peut pas briefer la voix.",
    "task_reports_not_subscribed": "L’agent n’est pas encore abonné aux comptes rendus de tâche du PA.",
    "ui_failures_not_subscribed": "L’agent n’est pas encore abonné aux affichages qui échouent : il ne pourrait pas "
                                  "les signaler.",
    "session_openings_not_subscribed": "L’agent n’est pas encore abonné à l’ouverture de la session : il ne pourrait pas "
                                       "préparer l’accueil.",
    "ui_requests_not_subscribed": "L’agent n’est pas encore abonné aux demandes d’affichage du PA.",
    "maestro_session_absent": "Aucun écran Maestro n’est connecté à Symphonia en ce moment.",
    "maestro_ui_capabilities_missing": "Ce Maestro n’a pas déclaré ses capacités d’écran à Symphonia.",
}
#: `fallback` (contrat § 4) → ce qui se passe à la place, tant que le rôle ne tourne pas.
FALLBACK_WORDS: Mapping[str, str] = {
    "legacy_announcements": "À la place : les annonces du PA sont dites telles quelles, sans tri par Speech.",
    "no_ui_brain": "À la place : aucun UI Brain ; l’écran reste à Maestro.",
    "pa_unavailable": "À la place : aucun assistant personnel ne répond.",
    "maestro_voice_config": "",
    "none": "",
}
#: Refus de `PUT /api/maestro/brains/<role>` (contrat § 8) et du relais de Maestro, dits en français quand le fil n'a
#: apporté que le code. Les codes du rôle d'assistant personnel passent tels quels, avec cette phrase générique.
REFUSAL_WORDS: Mapping[str, str] = {
    "brain_agent_not_found": "Cet agent n’existe pas ou ne vous est pas visible dans Symphonia.",
    "brain_agent_unavailable": "Cet agent est désactivé dans Symphonia : activez-le avant de le lier.",
    "brain_update_invalid": "Symphonia a refusé ce réglage (valeur hors bornes ou champ inconnu).",
    "brain_role_not_configurable": "La voix se règle dans Maestro, pas dans Symphonia.",
    "brain_role_unknown": "Ce rôle n’existe pas dans Symphonia.",
    "forbidden": "Symphonia exige un Super Admin pour changer les cerveaux partagés de ce serveur.",
    "agent_profile_not_found": "Cet agent n’existe pas dans Symphonia.",
    "agent_unavailable": "Cet agent ne peut pas devenir l’assistant personnel.",
    "previous_agent_in_use": "L’assistant précédent est encore utilisé ailleurs.",
    "role_holder_changed": "L’assistant personnel a changé entre-temps : relisez puis recommencez.",
    "maestro_brains_local_mode": "Mode local : aucun cerveau de Symphonia n’est branché.",
    "maestro_brains_unreachable": "Symphonia n’a pas répondu (Core ou le serveur est injoignable).",
    "maestro_brains_invalid": "Symphonia a répondu hors contrat : Maestro et Symphonia ne sont peut-être pas à jour.",
}

#: Forme des réglages de rôle déclarés par le contrat Symphonia (§ 3.3), pour dessiner un contrôle — jamais une
#: validation : Symphonia revalide et refuse (`brain_update_invalid`).
UI_FORMS = ("text", "chart", "table", "prefab", "board_object", "browser", "image", "file", "folder")
ROLE_SETTING_INPUTS: Mapping[str, tuple[Mapping[str, Any], ...]] = {
    "speech": ({"key": "rebrief_max_items", "label": "Rappels à la reprise d’une session", "kind": "integer",
                "min": 0, "max": 12, "default": 12,
                "help": "Combien d’éléments encore utiles Speech redonne à une nouvelle session vocale (0 : aucun)."},),
    "ui": ({"key": "max_mutations_per_run", "label": "Changements d’écran par décision", "kind": "integer",
            "min": 1, "max": 24, "default": 8,
            "help": "Au-delà, l’UI Brain s’arrête pour cette demande."},
           {"key": "preferred_forms", "label": "Formes préférées", "kind": "choices", "choices": UI_FORMS,
            "max_items": 4, "default": [],
            "help": "Indiquées à l’UI Brain comme préférence ; il garde le choix final."}),
}
FORM_LABELS: Mapping[str, str] = {
    "text": "Texte", "chart": "Graphique", "table": "Tableau", "prefab": "Prefab", "board_object": "Objet de Board",
    "browser": "Navigateur", "image": "Image", "file": "Fichier", "folder": "Dossier",
}


def state_words(binding: BrainBinding) -> tuple[str, str]:
    """`(raison, ce qui se passe à la place)` d'un rôle, en clair ; chaînes vides quand il n'y a rien à dire."""

    if binding.state == "bound":
        name = binding.display_name or binding.agent_key or ""
        reason = f"Lié à {name} dans Symphonia." if name else "Lié dans Symphonia."
        if binding.degraded_reason:
            reason += " " + DEGRADED_WORDS.get(binding.degraded_reason, binding.degraded_reason)
        return reason, ""
    if binding.state == "unbound":
        reason = "Aucun agent de Symphonia n’est lié à ce rôle."
    elif binding.state == "disabled":
        name = binding.display_name or binding.agent_key
        reason = f"Désactivé dans Symphonia{f' (agent gardé : {name})' if name else ''}."
    elif binding.state == "unavailable":
        reason = DEGRADED_WORDS.get(binding.degraded_reason or "", binding.degraded_reason or "Indisponible.")
    else:
        reason = ""
    return reason, FALLBACK_WORDS.get(binding.fallback, binding.fallback)


#: Ce que le Task Brain fait de sa parole, selon que Speech tourne (L5 / L7) : jamais « parle » quand Speech est lié.
TASK_FLOW_WORDS: Mapping[bool, str] = {True: "Rend compte à Speech.",
                                       False: "Parle directement à la voix (repli : Speech ne tourne pas)."}
#: Dernière décision de Speech (`outcome` / `reason_code` du fil d'activité) en clair ; un code inconnu s'affiche tel quel.
DECISION_WORDS: Mapping[str, str] = {
    "published_speak": "a parlé", "published_silent_context": "a briefé en silence", "ignored": "n'a rien publié",
    "speech_deadline": "délai tenu : parole de repli",
}


def _instant(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def speech_activity_words(last: Any) -> dict[str, Any]:
    """Dernière décision de Speech et durée de son dernier saut (T3 → T5 des marques, sinon la durée de l'étape) : lus de
    la dernière activité du rôle, jamais inventés. Vide sans activité."""

    if not isinstance(last, Mapping):
        return {}
    code = str(last.get("outcome") or last.get("reason_code") or last.get("error_code") or "")
    marks = last.get("marks") if isinstance(last.get("marks"), Mapping) else {}
    start, end = _instant(marks.get("T3")), _instant(marks.get("T5"))
    hop = round((end - start).total_seconds() * 1000) if start and end and end >= start else last.get("duration_ms")
    out: dict[str, Any] = {}
    if code:
        out["decision_words"] = DECISION_WORDS.get(code, code)
    if isinstance(hop, int) and not isinstance(hop, bool) and hop >= 0:
        out["hop_ms"] = hop
    return out


def binding_view(payload: Mapping[str, Any], binding: BrainBinding) -> dict[str, Any]:
    """Le rôle tel que le graphe et la fenêtre l'affichent : le fil (déjà validé), plus ses mots."""

    reason, fallback = state_words(binding)
    return {**deepcopy(dict(payload)), "state_words": STATE_WORDS.get(binding.state, binding.state),
            "reason_words": reason, "fallback_words": fallback}


def _node_state(binding: BrainBinding) -> str:
    return {"bound": "active", "unavailable": "unavailable"}.get(binding.state, "inactive")


_STATE_RANK = {"active": 0, "shadow": 1, "inactive": 2, "unavailable": 3}


def overlay_brains(snapshot: Mapping[str, Any], read: Mapping[str, Any] | None, *,
                   problem: tuple[str, str] | None = None) -> dict[str, Any]:
    """Le snapshot du graphe (dict) avec l'état des rôles de Symphonia posé sur leurs nœuds et leurs liaisons.

    `read` = la réponse validée de `GET /api/maestro/brains` (dict) ; `problem` = `(code, phrase)` quand elle n'a pas pu
    être lue : chaque nœud d'un rôle devient alors `unavailable` avec cette phrase — jamais un état supposé. Le
    snapshot reçoit `maestro_brains = {status, code?, reason?, symphonia_origin?}` ; chaque nœud d'un rôle reçoit
    `details.brain` (le rôle, ses mots, son agent). Un nœud garde le pire de son état local (Core arrêté…) et du rôle.
    """

    out = deepcopy(dict(snapshot))
    bindings: dict[str, tuple[Mapping[str, Any], BrainBinding]] = {}
    if read is not None and problem is None:
        parsed = BrainsSnapshot.from_payload(read)
        for raw, binding in zip(read["brains"], parsed.brains, strict=True):
            bindings[binding.maestro_brain_id] = (raw, binding)
        out["maestro_brains"] = {"status": "ok"}
    else:
        code, reason = problem or ("maestro_brains_unreachable", REFUSAL_WORDS["maestro_brains_unreachable"])
        out["maestro_brains"] = {"status": "unavailable", "code": code, "reason": reason}
    running: dict[str, bool] = {}
    for node in out.get("nodes", []):
        role = (node.get("details") or {}).get("brain_role")
        if role not in CONFIGURABLE_ROLES and role != "voice":
            continue
        entry = bindings.get(node["id"])
        if entry is None:
            if role == "voice":
                continue
            node["state"] = "unavailable"
            node["state_reason"] = out["maestro_brains"]["reason"]
            running[role] = False
            continue
        raw, binding = entry
        view = binding_view(raw, binding)
        node.setdefault("details", {})["brain"] = view
        running[role] = binding.runs
        if role == "voice":
            continue
        words = " ".join(part for part in (view["reason_words"], view["fallback_words"]) if part)
        remote = _node_state(binding)
        if role == "task":
            # Le PA n'est joignable que par Core : Core arrêté l'emporte sur un rôle lié (le pire des deux, deux raisons).
            local_state, local_reason = node.get("state", "unavailable"), node.get("state_reason", "")
            node["state"] = max(local_state, remote, key=lambda s: _STATE_RANK.get(s, 3))
            node["state_reason"] = " ".join(part for part in (words, local_reason if local_state != "active" else "")
                                            if part)
        else:
            # Speech et l'UI Brain tournent dans Symphonia : leur état EST celui du rôle (le mode historique du Tool
            # Brain local reste dans `details` et dans la fenêtre du cerveau).
            node["state"], node["state_reason"] = remote, words
    speech_on = running.get("speech", False) and out["maestro_brains"]["status"] == "ok"
    for node in out.get("nodes", []):
        view = (node.get("details") or {}).get("brain")
        if not isinstance(view, dict):
            continue
        if view.get("role") == "task":
            view["flow_words"] = TASK_FLOW_WORDS[speech_on]
        elif view.get("role") == "speech":
            view.update(speech_activity_words(view.get("last_activity")))
    present = {conn.get("id") for conn in out.get("connections", [])}
    kept: list[dict[str, Any]] = []
    for conn in out.get("connections", []):
        link = conn.get("id")
        if link in LINK_LABELS:
            conn["label"] = LINK_LABELS[link]
        if link == LINK_CORE_SPEECH:
            # Task → Voice n'existe QUE comme repli : Speech lié et capable de joindre Voice (arête de Speech présente),
            # elle disparaît ; sinon elle est le chemin d'aujourd'hui (L7), distincte (`fallback`), allumée seulement
            # si l'état est lu (jamais supposé : rôles illisibles = coupée).
            if speech_on and LINK_SPEECH_VOICE in present:
                # Speech lié : la réponse directe du PA va à la voix tout de suite (maestro-fluid-conversation, F2) --
                # l'arête Task → Voice est dessinée, normale (jamais `fallback`).
                conn["fallback"] = False
                conn["label"] = DIRECT_ANSWER_LABEL
                conn["enabled"] = True
                kept.append(conn)
                continue
            conn["fallback"] = True
            conn["enabled"] = out["maestro_brains"]["status"] == "ok"
        elif (role := ASSISTANT_LINKS.get(link)) is not None:
            if role == "speech" and not speech_on:
                continue  # une arête existe ssi son chemin existe dans cet état : sans Speech, aucune arête de Speech
            conn["enabled"] = running.get(role, False)
        kept.append(conn)
    if "connections" in out:
        out["connections"] = kept
    return out



def activity_targets(activity: BrainActivity, present_connections: set[str] | frozenset[str]) -> dict[str, Any]:
    """Le nœud et les liaisons qu'une étape d'activité a traversés : ce que le graphe fait pulser.

    Lu du contrat (§ 6, producteurs des Slices 02, 04, 05) et du pont de la Slice 03 : un réveil de Speech par un
    événement passe par les comptes rendus du PA, par une observation par ce que Voice a dit ; une publication
    `published_silent_context` passe par Core puis le contexte discret de Voice, `published_speak` par Core puis la
    parole ; un réveil de l'UI Brain passe par une demande d'affichage du PA. Seules les liaisons présentes sont nommées.
    """

    node = MAESTRO_GRAPH_IDS[activity.role]
    links: list[str] = []
    tone = {"failed": "bad", "noop": "quiet"}.get(activity.phase, "ok")
    woken = activity.phase in ("woken", "started")
    if activity.trigger in QUERY_TRIGGERS and activity.role in ("speech", "task") and activity.phase != "failed":
        links.append(LINK_SPEECH_QUERIES)  # Speech interroge le PA (`ask_task`), ou le PA répond : même arête
    elif activity.role == "task" and activity.phase == "completed" and activity.outcome.startswith("reported"):
        links.append(LINK_TASK_REPORTS)  # le PA rend compte à Speech (fin de tour, tour direct, avancement)
    elif activity.role == "speech" and woken and activity.trigger == "event":
        links.append(LINK_TASK_REPORTS)
    elif activity.role == "speech" and woken and activity.trigger == "voice_observation":
        links.append(LINK_VOICE_OBSERVATIONS)
    elif activity.role == "speech" and activity.phase == "completed" and activity.outcome in (
            "published_silent_context", "published_speak"):
        links.append(LINK_SPEECH_VOICE)
    elif activity.role == "speech" and activity.phase == "noop" and activity.reason_code == SPEECH_DEADLINE:
        # Délai du chemin chaud tenu : la parole de repli part quand même, par l'arête de Speech, d'un ton distinct.
        links.append(LINK_SPEECH_VOICE)
        tone = "warn"
    elif activity.role == "ui" and woken:
        links.append(LINK_UI_REQUESTS)
    return {"node": node, "connections": [link for link in links if link in present_connections], "tone": tone}


def settings_inputs(role: str) -> tuple[Mapping[str, Any], ...]:
    return ROLE_SETTING_INPUTS.get(role, ())


def refusal_words(code: str) -> str:
    return REFUSAL_WORDS.get(code, f"Symphonia a refusé ce changement ({code}).")


def agent_editor_url(origin: str | None, agent_key: str | None) -> str | None:
    """Le lien vers l'éditeur canonique de l'agent dans Symphonia (`/agents/<clé>`, `routes.js` de Symphonia)."""

    if not origin or not agent_key:
        return None
    from urllib.parse import quote

    return f"{origin.rstrip('/')}/agents/{quote(agent_key, safe='')}"


__all__ = [
    "ASSISTANT_LINKS", "BRIDGE_LINKS", "CONFIGURABLE_ROLES", "DEGRADED_WORDS", "FALLBACK_WORDS", "FORM_LABELS",
    "LINK_CORE_SPEECH", "LINK_LABELS", "LINK_SPEECH_QUERIES", "LINK_SPEECH_VOICE", "LINK_TASK_REPORTS",
    "LINK_UI_REQUESTS", "LINK_VOICE_OBSERVATIONS", "REFUSAL_WORDS", "ROLE_LABELS", "ROLE_OF_NODE", "ROLE_SETTING_INPUTS", "STATE_WORDS",
    "SWITCHABLE_ROLES", "UI_FORMS", "speech_bridge_built",
    "activity_targets", "agent_editor_url", "binding_view", "overlay_brains", "refusal_words", "settings_inputs",
    "state_words",
]
