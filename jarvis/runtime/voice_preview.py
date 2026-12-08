"""« Écouter » une voix : une courte session GPT-Live côté serveur qui dit une phrase neutre, rendue en WAV.

Contrat : `docs/voice-profiles.md` § Écoute. OpenAI ne documente aucune pré-écoute d'une voix : l'écoute EST une
session GPT-Live ordinaire (facturée à la minute active), ouverte avec la voix demandée, la même note
d'interprétation que Duplex, puis une phrase donnée par `session.commentary.append` hors délégation
(`delegation_id: null`, le chemin des annonces du PA, `docs/symphonia-assistant-mode.md` § 7 bis). L'audio
`session.output_audio.delta` est collecté jusqu'à ce que la voix se taise (`quiet_s`) ou jusqu'au plafond (`cap_s`),
puis la session est fermée (`session.close`, attente de `session.closed`) quoi qu'il arrive. La clé ne quitte pas le
serveur : la page ne reçoit que le WAV.

Le module réutilise l'adaptateur canonique `OpenAILiveFrontend` (mêmes bornes, même lecteur de fil) ; il ne déclare
pas la session à Core : elle est courte, bornée, et fermée dans un `finally` ; le Control Center journalise sa durée.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import io
import time
import uuid
import wave

from jarvis.adapters.openai_live_frontend import LiveConnector, OpenAILiveFrontend
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.domain.voice_events import (
    AssistantAudioChunk, AssistantTranscriptDelta, VoiceFrontendFailed, VoiceUsageSource, VoiceUsageUpdated,
)
from jarvis.domain.voice_frontend import (
    VoiceCorrelation, VoiceErrorCode, VoiceFrontendConfig, VoiceOperation, VoiceOperationStatus, VoicePcmFormat,
    VoiceStopReason, VoiceTextUpdate,
)
from jarvis.runtime.live_frontend_session import is_silent_pcm16
from jarvis.runtime.voice_profiles import LiveVoice, with_performance_note
from jarvis.v2_config import DEFAULT_LIVE_MODEL

PREVIEW_SAMPLE_RATE_HZ = 24000
#: Phrase neutre dite par l'écoute : courte (une minute active coûte), française, sans contenu personnel.
PREVIEW_SAMPLE_TEXT = (
    "Bonjour ! Voici un court essai de cette voix. Je peux vous répondre, vous accueillir et vous tenir au courant "
    "de ce qui se passe."
)
PREVIEW_INSTRUCTIONS = (
    "Tu es un essai de voix, sans conversation. Quand un texte t'est donné à dire, dis-le à voix haute en français, "
    "tel quel et une seule fois, sans rien ajouter avant ni après, sans poser de question."
)
#: Silence (après que la voix a parlé) au bout duquel l'écoute est finie.
DEFAULT_QUIET_S = 1.2
#: Plafond de la collecte audio : jamais plus que ça de session facturée pour une écoute.
DEFAULT_CAP_S = 15.0
#: Silence gardé après la dernière parole, pour ne pas couper la fin du dernier mot.
_TAIL_S = 0.3


class VoicePreviewError(Exception):
    def __init__(self, code: str, message: str, *, status: int, detail: str | None = None) -> None:
        super().__init__(message)
        self.code, self.status, self.detail = code, status, detail


@dataclass(frozen=True, slots=True)
class PreviewResult:
    pcm: bytes
    sample_rate_hz: int
    stop_reason: str  # quiet | cap | ended
    wall_s: float
    billed_s: float | None
    closed: bool

    @property
    def audio_s(self) -> float:
        return len(self.pcm) / 2 / self.sample_rate_hz

    def wav(self) -> bytes:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(self.sample_rate_hz)
            out.writeframes(self.pcm)
        return buffer.getvalue()


_START_FAILURES = {
    VoiceErrorCode.PROVIDER: ("voice_preview_refused", 502,
                              "OpenAI a refusé d'ouvrir une session avec cette voix (voix supprimée ou inaccessible "
                              "à cette clé ?)."),
    VoiceErrorCode.CLOSE_UNCONFIRMED: ("voice_preview_refused", 502,
                                       "OpenAI a fermé la session avant de l'ouvrir (voix supprimée ou inaccessible "
                                       "à cette clé ?)."),
    VoiceErrorCode.TIMEOUT: ("voice_preview_timeout", 504, "OpenAI n'a pas ouvert la session à temps."),
    VoiceErrorCode.TRANSPORT: ("voice_preview_network", 502, "Connexion à GPT-Live impossible depuis ce poste."),
}


class _Collector:
    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.collecting = True
        self.pcm = bytearray()
        self.voiced_end = 0
        self.spoke = False
        self.last_activity: float | None = None
        self.failure: str | None = None
        self.billed_s: float | None = None
        self.billed_final = False

    async def run(self, frontend: OpenAILiveFrontend) -> None:
        async for event in frontend.events():
            payload = event.payload
            if isinstance(payload, VoiceUsageUpdated):
                # Instantanés cumulatifs remplacés, jamais additionnés ; le compte final l'emporte.
                if payload.source is VoiceUsageSource.PROVIDER_FINAL:
                    self.billed_s, self.billed_final = payload.duration_s, True
                elif not self.billed_final:
                    self.billed_s = payload.duration_s
            elif isinstance(payload, VoiceFrontendFailed):
                self.failure = payload.error.safe_message or payload.error.code.value
            elif not self.collecting:
                continue
            elif isinstance(payload, AssistantTranscriptDelta):
                self.last_activity = self.clock()
            elif isinstance(payload, AssistantAudioChunk):
                chunk = payload.audio.pcm
                silent = is_silent_pcm16(chunk)
                if silent and not self.spoke:
                    continue  # GPT-Live diffuse du silence en continu : rien avant la première parole
                self.pcm.extend(chunk)
                if not silent:
                    self.spoke = True
                    self.voiced_end = len(self.pcm)
                    self.last_activity = self.clock()

    def audio(self, sample_rate_hz: int) -> bytes:
        tail = int(_TAIL_S * sample_rate_hz) * 2
        return bytes(self.pcm[:min(len(self.pcm), self.voiced_end + tail)])


async def render_preview(connector: LiveConnector, voice: LiveVoice, *, model: str = DEFAULT_LIVE_MODEL,
                         sample_text: str = PREVIEW_SAMPLE_TEXT, quiet_s: float = DEFAULT_QUIET_S,
                         cap_s: float = DEFAULT_CAP_S, start_timeout_s: float = 10.0, ack_timeout_s: float = 10.0,
                         close_timeout_s: float = 5.0, poll_s: float = 0.05,
                         clock: Callable[[], float] = time.monotonic) -> PreviewResult:
    """Ouvrir, faire dire `sample_text`, collecter, fermer. Lève `VoicePreviewError` (code, statut HTTP) sur échec.

    La session est fermée dans tous les cas, y compris quand l'appelant est annulé ; `closed` dit si
    `session.closed` a été observé.
    """

    began = clock()
    frontend = OpenAILiveFrontend(connector, voice=voice.voice_id, start_timeout_s=start_timeout_s,
                                  ack_timeout_s=ack_timeout_s, close_timeout_s=close_timeout_s,
                                  queue_limit=1024)
    instructions, _evidence = with_performance_note(PREVIEW_INSTRUCTIONS, voice.description)
    config = VoiceFrontendConfig(DuplexVoiceConfig(VoiceModelRef("openai", model)), instructions=instructions,
                                 input_format=VoicePcmFormat(PREVIEW_SAMPLE_RATE_HZ))
    session_id = f"voice-preview-{uuid.uuid4()}"

    def operation() -> VoiceOperation:
        return VoiceOperation(str(uuid.uuid4()), VoiceCorrelation(session_id))

    collector = _Collector(clock)
    reader: asyncio.Task[None] | None = None
    stop_reason = "ended"
    closed = False
    try:
        started = await frontend.start(config, operation=operation())
        if started.status is not VoiceOperationStatus.COMPLETED:
            code = started.error.code if started.error else VoiceErrorCode.PROVIDER
            preview_code, status, message = _START_FAILURES.get(
                code, ("voice_preview_failed", 502, "La session d'écoute n'a pas pu s'ouvrir."))
            raise VoicePreviewError(preview_code, message, status=status, detail=code.value)
        # Le lecteur tourne dès l'ouverture : GPT-Live diffuse des blocs de silence avant même la phrase demandée.
        reader = asyncio.create_task(collector.run(frontend), name="jarvis-voice-preview-reader")
        spoken = await frontend.append_spoken_result(VoiceTextUpdate(sample_text), operation=operation())
        if spoken.status is not VoiceOperationStatus.COMPLETED:
            timeout = spoken.error is not None and spoken.error.code is VoiceErrorCode.TIMEOUT
            raise VoicePreviewError("voice_preview_timeout" if timeout else "voice_preview_failed",
                                    "GPT-Live n'a pas accusé la phrase d'essai." if timeout
                                    else "GPT-Live a refusé la phrase d'essai.",
                                    status=504 if timeout else 502,
                                    detail=spoken.error.code.value if spoken.error else None)
        deadline = clock() + cap_s
        while True:
            now = clock()
            if collector.failure is not None or reader.done():
                stop_reason = "ended"
                break
            if now >= deadline:
                stop_reason = "cap"
                break
            if collector.spoke and collector.last_activity is not None and now - collector.last_activity >= quiet_s:
                stop_reason = "quiet"
                break
            await asyncio.sleep(poll_s)
        collector.collecting = False
        if collector.failure is not None:
            raise VoicePreviewError("voice_preview_failed", "La session d'écoute s'est interrompue.", status=502,
                                    detail=collector.failure[:200])
        if not collector.spoke:
            raise VoicePreviewError("voice_preview_silent", "La session s'est ouverte mais la voix n'a rien dit.",
                                    status=502, detail=stop_reason)
    finally:
        collector.collecting = False
        # Fermeture possédée par ce module : elle survit à l'annulation de l'appelant (navigateur parti).
        closed = await asyncio.shield(_close(frontend, operation(), close_timeout_s))
        if reader is not None:
            try:
                await asyncio.wait_for(asyncio.shield(reader), timeout=close_timeout_s)
            except (TimeoutError, asyncio.CancelledError):
                reader.cancel()  # argued: the stream is bounded by the close above; a stuck reader is dropped
    return PreviewResult(collector.audio(PREVIEW_SAMPLE_RATE_HZ), PREVIEW_SAMPLE_RATE_HZ, stop_reason,
                         clock() - began, collector.billed_s, closed)


async def _close(frontend: OpenAILiveFrontend, operation: VoiceOperation, close_timeout_s: float) -> bool:
    result = await frontend.stop(VoiceStopReason.USER, operation=operation)
    try:
        await asyncio.wait_for(frontend.wait_transport_closed(), timeout=close_timeout_s * 2)
    except TimeoutError:
        pass  # argued: `closed` below already reports the unconfirmed close; the adapter's cleanup is itself bounded
    return result.status is VoiceOperationStatus.COMPLETED
