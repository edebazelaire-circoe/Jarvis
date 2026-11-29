"""Ce que la voix a généré, une ligne par réponse du fournisseur : `voice.assistant.generated`.

Handoff `maestro-latency-navigation-home-app-store`, Slice 01, décision PM-D2. Le
29 novembre 2026, un réflexe a été entendu deux fois sous Windows et rien, en mode
Maestro, ne disait ce que la surface avait généré : la ligne `voice.assistant` du
chemin historique n'existe pas sur le chemin canonique (`realtime_audio`, branche
`canonical_history`). Ce module la remplace pour la réponse du cerveau **et** le
réflexe, au `response.done` de chaque sortie (`AssistantGenerationFinished`).

Ce qu'une ligne permet de trancher (procédure : `docs/OPERATIONS.md`, « Tracer ce
que la voix a généré ») :

- une même phrase répétée **dans une génération** : une seule ligne, avec
  `repeated_sentences > 0`, ou plusieurs `audio_items`, ou `audio_ms` sans
  rapport avec `words` ;
- **deux sorties** : deux lignes, deux `output_id` / `response_id`, la même
  `correlation_id` ;
- une réponse utile qui ajoute son propre accusé : `words` dépasse `requested_words`
  d'au moins deux mots (un nombre écrit en chiffres, lu en lettres, en ajoute parfois
  un ; seul le texte de diagnostic le confirme).

Confidentialité : identifiants, provenance, comptes et durées seulement. Le texte
généré n'entre dans la ligne que si le réglage local de diagnostic est actif
(`JARVIS_VOICE_TRACE_TEXT`, désactivé par défaut), borné à `TEXT_LIMIT`
caractères. Observateur pur : aucune entrée/sortie, aucun effet sur la parole ;
l'appelant écrit la ligne.

Limite : seul le chemin OpenAI canonique (`RealtimeFrontendSession`) l'alimente.
GPT-Live n'a pas de `response.done` (fin constatée localement), Gemini reste sur
le chemin historique.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import re

from jarvis.domain.reflex_policy import normalized_phrase
from jarvis.domain.v2 import SpeechProvenance
from jarvis.domain.voice_events import (
    AssistantAudioChunk,
    AssistantGenerationFinished,
    AssistantTranscriptCompleted,
    VoiceEvent,
    VoiceUsageUpdated,
)

GENERATED_KIND = "voice.assistant.generated"
GENERATED_FAILED_KIND = "voice.assistant.generated_failed"
#: Texte généré au plus, en caractères, et seulement en mode diagnostic.
TEXT_LIMIT = 600
#: Sorties suivies à la fois (une session en a au plus une ou deux en vol).
MAX_OUTPUTS = 128
#: Parties décrites dans une ligne (une réponse normale en a une).
MAX_PARTS = 16
#: Séparateur des parties dans le texte de diagnostic : rend visible un second élément audio.
PART_SEPARATOR = " | "

#: Provenances d'une sortie. Celles d'une demande de parole viennent de la demande
#: (`SpeechRequest.provenance` : `brain.speech`, `system.notification`).
PROVENANCE_REFLEX = SpeechProvenance.SURFACE_REFLEX.value
PROVENANCE_CONVERSATION = "surface.conversation"
#: Réponse que JARVIS n'a pas demandée lui-même (VAD du fournisseur, suite d'un outil).
PROVENANCE_UNREQUESTED = "surface.unrequested"

_SENTENCE_END = re.compile(r"[.!?…]+")


@dataclass(slots=True)
class _Generation:
    provenance: str = PROVENANCE_UNREQUESTED
    requested_chars: int | None = None
    requested_words: int | None = None
    audio_bytes: int = 0
    audio_ms: float = 0.0
    #: Parties vues dans l'audio, dans l'ordre : `(item_id, content_index)`.
    parts: dict[tuple[str, int], None] = field(default_factory=dict)
    transcripts: dict[tuple[str, int], str] = field(default_factory=dict)
    output_tokens: int | None = None


def repeated_sentences(texts: list[str]) -> int:
    """Phrases dites plus d'une fois dans une génération (comparées normalisées)."""

    sentences = [normalized_phrase(piece) for text in texts for piece in _SENTENCE_END.split(text)]
    sentences = [sentence for sentence in sentences if sentence]
    return len(sentences) - len(set(sentences))


class VoiceGenerationTrace:
    """Accumule, par `output_id`, ce que le fournisseur génère, et rend la ligne au `response.done`.

    Propriété : la façade canonique, sur sa seule boucle asyncio ; aucun verrou.
    Mémoire bornée : `MAX_OUTPUTS` sorties, `MAX_PARTS` parties par ligne.
    """

    def __init__(self, *, include_text: bool = False) -> None:
        self.include_text = bool(include_text)
        self._outputs: OrderedDict[str, _Generation] = OrderedDict()
        #: Total cumulé de jetons de sortie de la session, pour en tirer ceux de chaque réponse.
        self._output_tokens_total: int | None = 0

    def register(self, output_id: str | None, provenance: str, *, requested_text: str | None = None) -> None:
        """Dire d'où vient une sortie que JARVIS vient de demander (avant ou juste après l'envoi).

        `requested_text` : le texte que le cerveau a demandé de dire ; seules sa longueur
        et son nombre de mots sont retenus.
        """

        if not output_id:
            return
        generation = self._entry(output_id)
        generation.provenance = provenance
        if requested_text is not None:
            generation.requested_chars = len(requested_text.strip())
            generation.requested_words = len(requested_text.split())

    def observe(self, event: VoiceEvent) -> dict[str, object] | None:
        """Suivre un évènement canonique ; au `response.done`, rendre les données de la ligne."""

        payload, output_id = event.payload, event.correlation.output_id
        if isinstance(payload, VoiceUsageUpdated):
            # Compteurs cumulés de session (`VoiceUsageUpdated`) : la différence est la réponse.
            # Émis juste avant le `AssistantGenerationFinished` de la même réponse.
            previous, total = self._output_tokens_total, payload.output_tokens
            self._output_tokens_total = total
            if output_id and type(previous) is int and type(total) is int and total >= previous:
                self._entry(output_id).output_tokens = total - previous
            return None
        if not output_id:
            return None
        if isinstance(payload, AssistantAudioChunk):
            generation = self._entry(output_id)
            size = len(payload.audio.pcm)
            generation.audio_bytes += size
            generation.audio_ms += size * 1000 / (payload.audio.format.sample_rate_hz * 2)
            if payload.part is not None and len(generation.parts) < MAX_PARTS:
                generation.parts.setdefault((payload.part.item_id, payload.part.content_index), None)
        elif isinstance(payload, AssistantTranscriptCompleted) and payload.part is not None:
            generation = self._entry(output_id)
            key = (payload.part.item_id, payload.part.content_index)
            if key in generation.transcripts or len(generation.transcripts) < MAX_PARTS:
                generation.transcripts[key] = payload.text
        elif isinstance(payload, AssistantGenerationFinished):
            return self._finish(event, payload, output_id)
        return None

    def _entry(self, output_id: str) -> _Generation:
        generation = self._outputs.get(output_id)
        if generation is None:
            generation = self._outputs[output_id] = _Generation()
            while len(self._outputs) > MAX_OUTPUTS:
                self._outputs.popitem(last=False)
        else:
            self._outputs.move_to_end(output_id)
        return generation

    def _finish(self, event: VoiceEvent, payload: AssistantGenerationFinished, output_id: str) -> dict[str, object]:
        generation = self._outputs.pop(output_id, None) or _Generation()
        if payload.audio_parts is not None:
            # Inventaire final du fournisseur : la seule liste qui fasse foi.
            inventory = "final"
            transcripts = payload.audio_transcripts or (None,) * len(payload.audio_parts)
            parts = [(part.item_id, part.content_index,
                      text if text is not None else generation.transcripts.get((part.item_id, part.content_index)))
                     for part, text in zip(payload.audio_parts, transcripts)]
        else:
            # Réponse annulée ou incomplète : ce que le flux a montré.
            inventory = "stream"
            keys = list(generation.parts) + [key for key in generation.transcripts if key not in generation.parts]
            parts = [(item, index, generation.transcripts.get((item, index))) for item, index in keys]
        texts = [text.strip() for _item, _index, text in parts if text and text.strip()]
        known = any(text is not None for _item, _index, text in parts)
        correlation = event.correlation
        data: dict[str, object] = {
            "session_id": correlation.session_id,
            "output_id": output_id,
            "speech_id": correlation.speech_id,
            "response_id": correlation.provider_output_id,
            "item_id": parts[0][0] if parts else correlation.provider_item_id,
            "content_index": parts[0][1] if parts else None,
            "correlation_id": correlation.source_correlation_id,
            "turn_id": correlation.turn_id,
            "work_id": correlation.backend_work_id,
            "provenance": generation.provenance,
            "status": payload.status.value,
            "inventory": inventory,
            "audio_items": len({item for item, _index, _text in parts}),
            "audio_parts": len(parts),
            "parts": [{"item_id": item, "content_index": index,
                       "chars": len(text.strip()) if text is not None else None,
                       "words": len(text.split()) if text is not None else None}
                      for item, index, text in parts[:MAX_PARTS]],
            "chars": sum(len(text) for text in texts) if known else None,
            "words": sum(len(text.split()) for text in texts) if known else None,
            "requested_chars": generation.requested_chars,
            "requested_words": generation.requested_words,
            "repeated_sentences": repeated_sentences(texts) if known else None,
            "audio_ms": round(generation.audio_ms),
            "audio_bytes": generation.audio_bytes,
            "output_tokens": generation.output_tokens,
            "monotonic_ms": event.observation.monotonic_ns // 1_000_000,
            "text_included": self.include_text,
        }
        if self.include_text:
            text = PART_SEPARATOR.join(texts)
            data["text"] = text[:TEXT_LIMIT]
            data["text_truncated"] = len(text) > TEXT_LIMIT
        return data
