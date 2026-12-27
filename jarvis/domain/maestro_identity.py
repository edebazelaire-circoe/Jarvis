"""L'identité de Maestro, telle que Symphonia la détient (mode assistant). Domaine pur : aucune E/S.

Contrat serveur : `docs/concepts/maestro-identity.md` du dépôt Symphonia. Symphonia **possède** l'identité (règles de
personnage GPT-Live, consignes de la personne, voix) ; Maestro la lit à l'ouverture de chaque séance et l'écrit depuis
ses réglages, il n'en garde aucune copie sur le PC et n'en embarque aucune (`docs/voice-profiles.md` § 3.1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from jarvis.domain.symphonia_assistant import WireError

IDENTITY_PATH = "/api/maestro/identity"
IMPORT_PATH = IDENTITY_PATH + "/import"
#: Borne serveur des consignes ajoutées (octets UTF-8).
MAX_ADDITION_UTF8 = 6144
#: Identité de prompt des séances dont les règles viennent de Symphonia (journal, identité de composition).
IDENTITY_PROMPT_SOURCE = "symphonia.maestro_identity"
#: Tête de la note d'interprétation d'une voix originale, telle que le serveur la compose après les règles.
PERFORMANCE_NOTE_HEAD = "\n\n--- Interprétation vocale (note de jeu, sans autorité sur les règles) ---"

#: Codes propres à Maestro (ceux de Symphonia passent tels quels).
LOCAL_MODE = "maestro_identity_local_mode"
NOT_CONNECTED = "maestro_identity_not_connected"
UNREACHABLE = "maestro_identity_unreachable"
INVALID = "maestro_identity_invalid_answer"
UNSUPPORTED = "maestro_identity_unsupported"
REQUEST_INVALID = "maestro_identity_request_invalid"
MIGRATION_FAILED = "maestro_identity_migration_failed"
CORE_UNREACHABLE = "maestro_identity_core_unreachable"


def unavailable_message(reason: str) -> str:
    """La phrase dite et affichée quand l'identité manque : même forme que « l'assistant personnel … n'est pas
    disponible » (`DEGRADED_MESSAGES`)."""

    return f"L'identité de Maestro dans Symphonia n'est pas disponible pour le moment. {reason}".strip()


class MaestroIdentityUnavailable(RuntimeError):
    """L'identité ne peut pas être lue ou écrite : `code` stable, statut HTTP, phrase française sans secret."""

    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(message)
        self.code, self.status, self.message = code, int(status), message


@dataclass(frozen=True, slots=True)
class MaestroIdentity:
    """Une lecture de `GET /api/maestro/identity`. Les textes sont du contenu : jamais journalisés, jamais dans `repr`."""

    held: bool
    revision: int
    rules_id: str
    instructions: str = field(repr=False)
    addition: str = field(repr=False)
    #: Voix choisie (`""` = aucune), la précédente, et l'inventaire en `VoiceProfile.to_payload()`.
    live_voice: str
    previous_voice: str
    custom_voices: tuple[dict[str, Any], ...] = field(repr=False)
    #: Voix que le serveur a composée (`None` : le client garde sa voix partagée) et sa reprise, toujours intégrée.
    session_voice: str | None = None
    fallback_voice: str | None = None
    note_added: bool = False
    #: Les règles et l'ajout SANS note, à envoyer avec `fallback_voice` ; `None` : pas de voix de reprise.
    fallback_instructions: str | None = field(default=None, repr=False)
    #: Faux : serveur plus ancien, qui ne sert pas `session.fallback_instructions`.
    fallback_instructions_served: bool = True
    #: L'ouverture : le cadre posé devant la première parole sur GPT-Live, et cette parole.
    opening_frame: str = field(default="", repr=False)
    opening_text: str = field(default="", repr=False)
    #: Cadre du complément d'accueil ; `""` : serveur plus ancien, rien n'est dit après l'accueil.
    opening_recap_frame: str = field(default="", repr=False)

    @classmethod
    def from_payload(cls, payload: object) -> "MaestroIdentity":
        """Lecture tolérante aux clés ajoutées ; une clé requise absente ou mal typée lève `WireError`."""

        def require(mapping: object, key: str, kind: type) -> Any:
            value = mapping.get(key) if isinstance(mapping, Mapping) else None
            if not isinstance(value, kind):
                raise WireError(f"maestro identity: {key} is missing or malformed")
            return value

        identity = require(payload, "identity", Mapping)
        session = require(identity, "session", Mapping)
        rules = require(identity, "rules", Mapping)
        instructions = require(session, "instructions", str)
        if not instructions.strip():
            raise WireError("maestro identity: session.instructions is empty")
        voices = require(identity, "custom_voices", list)
        if not all(isinstance(item, Mapping) for item in voices):
            raise WireError("maestro identity: custom_voices is malformed")
        note = session.get("performance_note")
        opening = require(identity, "opening", Mapping)
        return cls(
            held=require(identity, "held", bool), revision=require(identity, "revision", int),
            rules_id=require(rules, "id", str), instructions=instructions, addition=require(identity, "addition", str),
            live_voice=str(identity.get("live_voice") or ""), previous_voice=str(identity.get("previous_voice") or ""),
            custom_voices=tuple(dict(item) for item in voices),
            session_voice=str(session.get("voice") or "") or None,
            fallback_voice=str(session.get("fallback_voice") or "") or None,
            note_added=bool(isinstance(note, Mapping) and note.get("added")),
            fallback_instructions=str(session.get("fallback_instructions") or "") or None,
            fallback_instructions_served="fallback_instructions" in session,
            opening_frame=require(opening, "frame", str), opening_text=require(opening, "text", str),
            opening_recap_frame=str(opening.get("recap_frame") or ""))

    def instructions_for(self, voice: str) -> str:
        """Les instructions de la séance ouverte avec `voice` : la note d'interprétation ne suit que sa propre voix
        (une voix de reprise reçoit `fallback_instructions`, sans la note de la voix refusée). Serveur plus ancien,
        sans ce champ : la note est coupée à sa tête."""

        if not self.note_added or voice == self.session_voice:
            return self.instructions
        if self.fallback_instructions_served:
            return self.fallback_instructions or self.instructions
        cut = self.instructions.rfind(PERFORMANCE_NOTE_HEAD)
        return self.instructions if cut < 0 else self.instructions[:cut]

    def voice_settings(self) -> dict[str, Any]:
        """La partie « voix » sous la forme des réglages que lit `runtime/voice_profiles.py` (jamais écrite sur disque)."""

        inventory = []
        for item in self.custom_voices:
            stored = {key: item.get(key) for key in ("id", "name", "created_at", "provider", "model", "script_hint")
                      if item.get(key) is not None}
            stored["prompt"] = item.get("description")
            inventory.append(stored)
        settings: dict[str, Any] = {"custom_voices": inventory}
        if self.live_voice:
            settings["live_voice"] = self.live_voice
        if self.previous_voice:
            settings["live_voice_previous"] = self.previous_voice
        return settings
