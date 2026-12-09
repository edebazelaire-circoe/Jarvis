"""Création d'une voix originale OpenAI (Prompt-to-Voice), `POST /v1/audio/voices`.

Contrat fournisseur relu le 2026-12-08 (`docs/voice-profiles.md` § Fournisseur) : corps
`{"type": "prompt", "name", "prompt", "model": "auto", "script_hint"?}`, réponse
`{"object": "audio.voice", "id": "voice_…", "name", "created_at", "type": "prompt", "prompt"}`. Chaque appel crée
une voix (100 par organisation), gratuitement ; la création n'est pas compatible ZDR. Aucun audio n'est envoyé ni
reçu : pas de clonage (D03).

Les refus sont traduits en codes stables et en phrases françaises (`VoiceCreationError`) ; seul un message court du
fournisseur, déjà nettoyé par `openai_http.safe_provider_message`, peut les accompagner. La clé ne quitte pas
`OpenAIHTTP`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from jarvis.domain.errors import ProviderError
from jarvis.runtime.voice_profiles import is_custom_voice_id
from .openai_http import OpenAIHTTP

VOICES_PATH = "/audio/voices"
#: Modèle de création demandé : le seul documenté pour les voix prompt.
CREATION_MODEL = "auto"


class VoiceCreationError(Exception):
    """Refus nommé de la création : `code` stable, `status` HTTP de la route, message affichable, cause fournisseur."""

    def __init__(self, code: str, message: str, *, status: int, provider_status: int | None = None,
                 provider_message: str | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.code, self.status = code, status
        self.provider_status, self.provider_message, self.retryable = provider_status, provider_message, retryable


@dataclass(frozen=True, slots=True)
class CreatedVoice:
    id: str
    name: str
    created_at: int | None
    model: str | None


# (code, statut de la route, phrase) par statut HTTP du fournisseur. 401/403 ne sont jamais rendus tels quels au
# navigateur : ce n'est pas la page qui est refusée mais la clé OpenAI de ce poste.
_STATUS_MAP: dict[int, tuple[str, int, str]] = {
    400: ("voice_provider_invalid", 422, "OpenAI a refusé la demande de voix (description ou texte d'essai)."),
    401: ("voice_provider_unauthorized", 502, "OpenAI refuse la clé de ce poste (clé invalide ou révoquée)."),
    403: ("voice_provider_forbidden", 502,
          "OpenAI refuse la création de voix pour ce compte (droits du projet, ou organisation en ZDR : la création "
          "de voix n'est pas compatible ZDR)."),
    404: ("voice_provider_not_found", 502, "OpenAI ne connaît pas ce service de voix pour ce compte."),
    409: ("voice_provider_conflict", 409, "OpenAI signale un conflit sur cette voix."),
    429: ("voice_provider_rate_limited", 429,
          "OpenAI limite les créations (quota, débit, ou limite de 100 voix par organisation atteinte)."),
}


def _mapped(exc: ProviderError) -> VoiceCreationError:
    status = exc.status_code
    if status is None:
        if "timeout" in str(exc).lower():
            return VoiceCreationError("voice_provider_timeout", "OpenAI n'a pas répondu à temps ; aucune voix n'est "
                                      "enregistrée. Réessayez.", status=504, retryable=True)
        return VoiceCreationError("voice_provider_network", "OpenAI est injoignable depuis ce poste (réseau).",
                                  status=502, retryable=True)
    if status in _STATUS_MAP:
        code, route_status, message = _STATUS_MAP[status]
    elif status >= 500:
        code, route_status, message = ("voice_provider_unavailable", 502,
                                       f"OpenAI est indisponible (HTTP {status}) ; réessayez plus tard.")
    else:
        code, route_status, message = ("voice_provider_refused", 502, f"OpenAI a refusé la création (HTTP {status}).")
    return VoiceCreationError(code, message, status=route_status, provider_status=status,
                              provider_message=exc.provider_message, retryable=exc.retryable)


class OpenAIVoiceCreator:
    def __init__(self, *, api_key: str, base_url: str = "https://api.openai.com/v1", timeout_s: float = 30.0,
                 client: httpx.AsyncClient | None = None) -> None:
        self.http = OpenAIHTTP(api_key=api_key, base_url=base_url, timeout_s=timeout_s, client=client)

    @staticmethod
    def payload(name: str, description: str, script_hint: str | None) -> dict[str, Any]:
        body: dict[str, Any] = {"type": "prompt", "name": name, "prompt": description, "model": CREATION_MODEL}
        if script_hint:
            body["script_hint"] = script_hint
        return body

    async def create(self, name: str, description: str, script_hint: str | None = None) -> CreatedVoice:
        try:
            response = await self.http.post_json(VOICES_PATH, self.payload(name, description, script_hint),
                                                 operation="voice_create")
        except ProviderError as exc:
            raise _mapped(exc) from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise VoiceCreationError("voice_provider_malformed", "Réponse illisible d'OpenAI : la voix a peut-être "
                                     "été créée, mais son identifiant est inconnu.", status=502) from exc
        voice_id = body.get("id") if isinstance(body, dict) else None
        if not is_custom_voice_id(voice_id):
            raise VoiceCreationError("voice_provider_malformed", "OpenAI n'a pas rendu d'identifiant voice_… : la "
                                     "voix a peut-être été créée, mais son identifiant est inconnu.", status=502)
        created = body.get("created_at")
        model = body.get("model")
        returned_name = body.get("name")
        return CreatedVoice(voice_id, returned_name if isinstance(returned_name, str) and returned_name else name,
                            created if type(created) is int and created >= 0 else None,
                            model if isinstance(model, str) and model else None)
