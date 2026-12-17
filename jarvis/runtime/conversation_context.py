"""Bounded history projection used by conversation initialization and analysis."""
from jarvis.domain.speech_bridge import CONTEXT_BRIEFING_KEY
from jarvis.domain.voice_frontend import VoiceContext, VoiceContextMessage, VoiceContextRole

#: Budget of the initial context, in UTF-8 bytes: the GPT-Live start payload refuses more (`openai_live_frontend`).
MAX_INITIAL_CONTEXT_BYTES = 8192
#: Share a Speech briefing may take of it (maestro-brains-v1 Slice 03): the recent turns keep the rest.
MAX_BRIEFING_BYTES = 3000


def _fit_lines(text: str, limit: int) -> str:
    """Whole lines of `text` that fit in `limit` UTF-8 bytes (the header line first); empty when not even it fits."""
    kept, size = [], 0
    for line in text.splitlines():
        cost = len(line.encode("utf-8")) + (1 if kept else 0)
        if size + cost > limit:
            break
        kept.append(line)
        size += cost
    return "\n".join(kept) if len(kept) > 1 else ""


def _fit_briefing(text: str, limit: int) -> str:
    """Le briefing de Speech dans `limit` octets, le contexte d'ouverture d'abord (Slice 11, `maestro-speech-owns-voice`).

    Le briefing peut s'ouvrir par un bloc `contexte d'ouverture` séparé du reste par une ligne vide : il est servi avant les
    éléments permanents, même seul sur une ligne (la règle « l'en-tête ne va pas seul » ne vaut que pour la liste
    permanente) ; ce qui reste de la borne va à la liste permanente. Sans ce bloc : comportement historique."""

    head, sep, tail = text.partition("\n\n")
    if not sep:
        return _fit_lines(text, limit)
    kept, size = [], 0
    for line in head.splitlines():
        cost = len(line.encode("utf-8")) + (1 if kept else 0)
        if size + cost > limit:
            break
        kept.append(line)
        size += cost
    opening = "\n".join(kept)
    if not opening:
        return _fit_lines(tail, limit)
    standing = _fit_lines(tail, limit - size - 2)
    return f"{opening}\n\n{standing}" if standing else opening


def selected_voice_context(context: dict, *, speech_only: bool = False) -> VoiceContext:
    """Le contexte remis à GPT-Live au démarrage d'une séance.

    `speech_only` (Maestro, mode assistant, G4 : Speech est la seule source du contexte de la voix) : rien que le briefing de Speech.
    Pas les derniers tours de la conversation partagée (les échanges des séances d'avant, rejoués à chaque ouverture : la voix
    « ne peut que me reparler de la même interaction en boucle », 17/12/2026 17:53 ; `initial_context_messages: 2`, 3204 octets, sur
    la même `conversation_id` d'une séance à l'autre), ni le contexte de travail d'une bascule de pile. Ce qui est clos ou rejeté ne
    revient pas : Speech le retire de son briefing (`supersedes`, notes `closed:*`)."""

    briefing = context.get(CONTEXT_BRIEFING_KEY)
    briefing = _fit_briefing(briefing, MAX_BRIEFING_BYTES) if isinstance(briefing, str) else ""
    task_context = context.get("switch_task_context")
    task_context = task_context if isinstance(task_context, str) and 0 < len(task_context) <= 4096 and not speech_only else ""
    # Without a briefing the historical budget (8192 characters of turns) is unchanged; with one, the turns share
    # the provider's byte budget with it, so the start payload never grows past what GPT-Live accepts.
    budget = (MAX_INITIAL_CONTEXT_BYTES - len(briefing.encode("utf-8")) - len(task_context.encode("utf-8"))
              if briefing else 8192)

    def cost(text: str) -> int:
        return len(text.encode("utf-8")) if briefing else len(text)

    selected, size = [], 0
    for item in reversed([] if speech_only else context.get("recent_turns", [])[-8:]):
        if not isinstance(item, dict) or item.get("kind") not in ("user", "assistant"):
            continue
        if item.get("kind") == "assistant" and "voice_ledger" not in context:
            continue  # Legacy partial intended text is not confirmed heard context.
        text = item.get("content")
        if not isinstance(text, str) or len(text) > 8192 or size + cost(text) > budget:
            continue
        selected.append(VoiceContextMessage(VoiceContextRole(item["kind"]), text))
        size += cost(text)
    selected = list(reversed(selected))
    if briefing:
        # What Speech wants Voice to know when the session starts: quiet context, before the turns it explains.
        selected.insert(0, VoiceContextMessage(VoiceContextRole.DEVELOPER, briefing))
    if task_context:
        selected.append(VoiceContextMessage(VoiceContextRole.DEVELOPER, task_context))
    return VoiceContext(messages=tuple(selected))
