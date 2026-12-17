from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import threading
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from jarvis.audio.input_ownership import (
    OWNER_REALTIME_AUDIO,
    register_input_stream,
    release_input_stream,
)
from jarvis.core.conversation_event_emitter import journal_ref, journal_trace, safe_error_class
from jarvis.core.latency import (
    BRAIN_TURN_ACCEPTED as LATENCY_BRAIN_TURN_ACCEPTED,
    LOCAL_OUTPUT_STOPPED as LATENCY_LOCAL_OUTPUT_STOPPED,
    SURFACE_FIRST_AUDIO as LATENCY_SURFACE_FIRST_AUDIO,
    LatencyTracker,
)
from jarvis.domain.speaker import OwnerState, OwnerStateSnapshot, VerifierAvailability
from jarvis.domain.v2 import AddressingDecision, PlaybackCursor, ProtocolEnvelope, SpeechProvenance, new_id, utc_now
from jarvis.runtime.maestro_captions import CAPTION_EVENTS, MaestroCaptions
from jarvis.domain.voice_playback import (
    FLOOR_DECIDED, FLOOR_TAKEN, LIVE_OUTPUT_AUDIBLE, LIVE_OUTPUT_QUIESCENT,
    VoiceAudioPart, VoiceAudioPartExtent, VoiceDevicePlaybackProof,
    VoiceDevicePlaybackStatus, VoicePlaybackManifest,
)
from jarvis.domain.brain_context import BrainPresentationContext
from jarvis.domain.address_name import ADDRESS_NAMES, fold_text, mentions_address_name, opens_with_address_name
from jarvis.domain.conversation_events import ConversationEventType
from jarvis.domain.presentation_addressed_turn import (
    TurnAuthority,
    authority_after_open,
    decide_turn_authority,
    is_vocative_address,
)
from jarvis.ports.v2 import ConversationEventRecorder, RealtimeSession, supports_output_control
from jarvis.protocol.client import CoreProtocolError, LocalCoreClient
from jarvis.runtime.conversation_event_forwarder import PRODUCER_REALTIME_AUDIO, optional_id
from jarvis.runtime.journal import RuntimeJournal
from jarvis.runtime.output_admission import OutputAdmission, OutputAdmissionState
from jarvis.runtime.turn_filters import (
    SHORT_TURN_PLAYBACK_WINDOW_S, EchoGuard, is_stop_request, looks_like_request, mean_logprob, noise_reason,
    short_turn_reason, without_leading_fillers, words,
)

if TYPE_CHECKING:
    from jarvis.audio.duplex import CaptureProcessor
    from jarvis.ports.speaker import OwnerStateSource
    from jarvis.runtime.voice_evidence import VoiceEvidenceStore

# Signal de la capture duplex : l'utilisateur parle par-dessus JARVIS. Même
# valeur que `jarvis.audio.duplex.NEAR_END`, recopiée pour que ce module
# n'importe pas numpy (un test garde les deux en phase).
NEAR_END_SIGNAL = "near_end"
# Signal de la capture duplex : un préfixe du propriétaire a été rejoué vers le
# fournisseur (`jarvis.audio.duplex.OWNER_REPLAY`, recopié pour la même raison).
OWNER_REPLAY_SIGNAL = "owner_replay"
# Signal de la file de capture : une voix soutenue est captée (l'orbe passe au
# vert). Produit par `_deliver_capture` à partir des trames proches comptées par
# le détecteur ; une frappe ou un claquement, trop brefs, ne le déclenchent pas.
USER_VOICE_SIGNAL = "user_voice"
# Signal de la file d'envoi : un bloc portant un rejeu du propriétaire a tout de
# même été perdu. Ne vient pas de la capture ; produit par `_put_input`.
OWNER_REPLAY_DROPPED_SIGNAL = "owner_replay_dropped"


class BargeInAuthority(StrEnum):
    """Ce qui a le droit de faire taire JARVIS pendant qu'il parle (Solo Owner, tâche 05).

    Politique de *déclenchement* seulement. L'arrêt lui-même ne dépend pas
    d'elle : arrêt local d'abord, curseur figé, sorties reçues mises sur liste
    noire, puis annulation et troncature fournisseur en suivi best effort
    (`RealtimeConversationBridge._barge_in`).

    - `ACOUSTIC` : le comportement historique, salle ouverte. La parole proche
      captée localement ne change pas le volume ; le `speech_started` du
      fournisseur la coupe.
    - `OWNER` : Solo Owner (D04, D05, D09). Seule la confirmation locale du
      propriétaire par le vérificateur de locuteur coupe. La parole proche ne
      touche plus au volume ; `speech_started` ne sert qu'à corréler. Avec une
      capture qui sait rejouer (tâche 06), elle n'ouvre plus non plus le flux
      vers le fournisseur : c'est la confirmation du propriétaire qui l'ouvre,
      début de phrase rejoué — que JARVIS parle ou se taise (tâche 07). Une
      autre voix ne devient ni tour, ni réflexe, ni activité utile.
    """

    ACOUSTIC = "acoustic"
    OWNER = "owner"


#: Qui décide de couper JARVIS quand l'utilisateur lui parle par-dessus
#: (réglage Duplex `barge_in_decider`). Un seul point de décision dans le pont :
#: `RealtimeConversationBridge._local_decides_barge_in`. Les deux modes partagent
#: la même preuve locale (énergie, durée, marge sur l'écho) et la même coupure ;
#: seule diffère la question « le fournisseur doit-il confirmer ? ».
BARGE_IN_DECIDER_PROVIDER = "provider"
BARGE_IN_DECIDER_LOCAL = "local"
BARGE_IN_DECIDERS = (BARGE_IN_DECIDER_PROVIDER, BARGE_IN_DECIDER_LOCAL)


def _env_float(name: str, default: float, *, minimum: float = 0.0, maximum: float | None = None) -> float:
    """Seuil réglable par l'environnement, borné, sans jamais lever.

    Une valeur illisible ou hors bornes retombe sur le défaut : un `.env`
    mal tapé ne doit pas empêcher une session vocale de démarrer.
    """

    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip().replace(",", "."))
    except ValueError:
        return default
    if value != value or value < minimum:  # NaN inclus
        return default
    return value if maximum is None or value <= maximum else default


# -- Barge-in acoustique : seuils réglables (voir `docs/fixes/voice-duplex/`) --
#
# Le 18/09/2026, sur poste réel, JARVIS se coupait lui-même une à deux secondes
# après le début de chaque phrase. La chaîne : l'écho résiduel de sa propre voix
# franchit le détecteur de parole proche → la garde s'ouvre → le pré-roll (de
# l'écho) part au fournisseur → son VAD émet `speech_started` → le bridge baisse
# le volume et, `barge_in_sustain_s` plus tard, ne revérifiait que
# `_user_speaking`, c'est-à-dire le verrou du VAD du fournisseur, que ce même
# écho tient ouvert. La « parole soutenue » était donc une tautologie : la
# coupure était acquise dès la première bouffée d'écho.
#
# La preuve exigée est désormais locale et mesurée pendant la fenêtre : combien
# de trames de 10 ms le détecteur a réellement jugées « proches »
# (`CaptureProcessor.voiced_frames`), et de combien la plus forte a dépassé ses
# bornes. Sans capture duplex (piles de test, capture brute), rien n'a changé.

#: Attente d'un `speech_started` du fournisseur après un candidat acoustique,
#: avant de refermer la garde. Défaut historique : 1,5 s.
BARGE_IN_CONFIRM_S = _env_float("JARVIS_BARGE_IN_CONFIRM_S", 1.5, minimum=0.1, maximum=10.0)
#: Durée pendant laquelle la parole doit tenir avant de couper JARVIS. Portée de
#: 0,6 s (défaut historique) à 0,9 s : une bouffée d'écho est brève, et le duck
#: est maintenant assez doux et assez réversible pour qu'attendre ne s'entende
#: plus. Un vrai barge-in reste possible : il suffit de continuer à parler.
BARGE_IN_SUSTAIN_S = _env_float("JARVIS_BARGE_IN_SUSTAIN_S", 0.9, minimum=0.0, maximum=5.0)
#: Gain appliqué pendant la preuve. Porté de 0,3 (−10,5 dB, entendu comme une
#: coupure) à 0,6 (−4,4 dB) : l'utilisateur s'entend toujours pris en compte,
#: mais une fin de phrase traversée par un faux positif reste intelligible.
BARGE_IN_DUCK_GAIN = _env_float("JARVIS_BARGE_IN_DUCK_GAIN", 0.6, minimum=0.05, maximum=1.0)
#: Voix locale cumulée exigée dans la fenêtre avant de couper, en millisecondes
#: de trames « proches ». Nouveau : avant, zéro milliseconde suffisait.
BARGE_IN_MIN_VOICED_MS = _env_float("JARVIS_BARGE_IN_MIN_VOICED_MS", 350.0, minimum=0.0, maximum=5000.0)
#: Silence local toléré à l'intérieur de la fenêtre. Au-delà, le candidat est
#: rejeté **tout de suite** et le volume revient : plus d'atténuation tenue
#: jusqu'au bout de l'énoncé. Assez long pour une occlusive ou une respiration.
BARGE_IN_SILENCE_GRACE_MS = _env_float("JARVIS_BARGE_IN_SILENCE_GRACE_MS", 300.0, minimum=50.0, maximum=5000.0)
#: Dépassement le plus fort exigé sur la fenêtre (dB au-dessus de la plus
#: contraignante des bornes du détecteur). Une vraie voix dépasse largement ;
#: une bouffée d'écho rase la marge. Nouveau : avant, aucun seuil d'énergie.
BARGE_IN_MIN_MARGIN_DB = _env_float("JARVIS_BARGE_IN_MIN_MARGIN_DB", 6.0, minimum=0.0, maximum=60.0)
#: Pas d'échantillonnage de la preuve pendant la fenêtre.
BARGE_IN_POLL_S = _env_float("JARVIS_BARGE_IN_POLL_MS", 50.0, minimum=10.0, maximum=500.0) / 1000.0
#: Durée d'une trame du détecteur de parole proche (`jarvis.audio.duplex`).
NEAR_END_FRAME_MS = 10

# -- Barge-in pendant la réflexion (19/09/2026) -------------------------------
#
# Jusqu'ici l'interruption n'était armée que pendant la parole : les deux portes
# du barge-in (`_on_near_end` et `realtime.speech_started`) exigeaient
# `_output_live()`, c'est-à-dire de l'audio en train de jouer ou déjà reçu. Tant
# que le cerveau réfléchissait — écran violet — parler ne produisait rien : le
# tour continuait, et sa réponse arrivait ensuite par-dessus la question
# suivante. L'utilisateur devait attendre.
#
# La porte s'ouvre désormais aussi quand le cerveau **tient la main sans rien
# dire**. La preuve exigée ne change pas d'un iota : mêmes millisecondes de voix
# locale, même marge d'énergie, même `speech_started` du fournisseur. Elle est
# simplement plus sûre là qu'ailleurs — JARVIS ne parlant pas, il n'y a pas
# d'écho à confondre avec l'utilisateur, et c'est l'écho qui avait provoqué les
# treize fausses coupures du 18/09.
#
#: Au-delà, un cerveau qui n'a jamais rien dit ne tient plus la main : sans
#: cette borne, un tour perdu (Core redémarré, réponse muette) laisserait le
#: barge-in armé pour toujours sur une conversation en veille.
THINKING_FLOOR_MAX_S = _env_float("JARVIS_BARGE_IN_THINKING_MAX_S", 180.0, minimum=1.0, maximum=3600.0)

# Diagnostics du barge-in Solo Owner : scalaires seulement, jamais d'audio ni
# d'empreinte vocale. Les instants sont ceux de l'horloge de la capture.
BARGE_IN_AUTHORITY_KIND = "voice.barge_in.authority"
BARGE_IN_OWNER_CONFIRMED_KIND = "voice.barge_in.owner_confirmed"
BARGE_IN_PROVIDER_ADVISORY_KIND = "voice.barge_in.provider_advisory"
# Rejeu du début de phrase du propriétaire (tâche 06) : mêmes règles.
OWNER_REPLAY_KIND = "voice.owner.replay"
# Solo Owner, entrée filtrée par l'identité (tâche 07). Entrée écartée : raison,
# scalaires, jamais le texte ni l'audio. Même nom que l'évènement de la capture
# (`jarvis.audio.speaker_shadow.OWNER_INPUT_DROPPED`), `source` les distingue.
INPUT_NON_OWNER_DROPPED_KIND = "voice.input.non_owner_dropped"
# Segment transcrit puis écarté (bruit, écho, doute en voie directe). Le
# message est fixe : motif, code et `chars` vont dans `data`, les mots jamais
# (Issue 002 du dossier 2026-09, close en Slice 11), dans tous les modes.
_DROPPED_TRANSCRIPT_MESSAGE = "Segment écarté : texte non journalisé"
#: Mise en veille vocale (D2, Slice 06) : un ensemble FERMÉ de phrases, reconnues
#: en entier (tous les mots, ponctuation ignorée), jamais au milieu d'une demande.
#: « Jarvis mute » d'abord ; « stop listening » / « arrête d'écouter » sont ses
#: variantes, sur le même chemin (`on_mute`) - pas de détecteur ni d'état de plus.
#: Rien de libre : « va dormir », « go to sleep », « stop » seul restent des
#: demandes ordinaires. Règle du nom (D8, `jarvis/domain/address_name.py`) :
#: « Maestro mute » vaut « Jarvis mute », chaque nom ouvre les mêmes formules.
SLEEP_COMMAND_TAILS: tuple[tuple[str, ...], ...] = (
    ("mute",),
    ("stop", "listening"),
    ("arrête", "d", "écouter"),
    ("arrete", "d", "ecouter"),
)
SLEEP_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    (name, *tail) for name in ADDRESS_NAMES for tail in SLEEP_COMMAND_TAILS
)


def is_sleep_command(text: str) -> bool:
    """Vrai si la phrase entière est une commande de veille (liste fermée `SLEEP_COMMANDS`).

    La ponctuation devient une séparation (« Jarvis, mute », « d'écouter ») ;
    une négation, une mention ou un mot en plus n'est pas une commande.
    """

    words = "".join(
        " " if unicodedata.category(char).startswith("P") else char
        for char in text.casefold()
    ).split()
    if words:
        # Le nom se compare sans ses accents (« Maëstro mute ») ; la suite garde
        # ses deux graphies listées, comme avant.
        words[0] = fold_text(words[0])
    return tuple(words) in SLEEP_COMMANDS


# Solo Owner refusé ou suspendu : code stable et message en clair.
AUTHORIZATION_REFUSED_KIND = "voice.authorization_refused"

# Télémétrie de latence (docs/04-testing-and-quality.md, « Latency telemetry »).
# Le journal ne porte que des identifiants, des types et des durées : la clé de
# jointure est nommée dans la charge utile, jamais le texte qui l'a produite.
LATENCY_SURFACE_FIRST_AUDIO_KIND = "voice.latency.surface_first_audio"
LATENCY_FIRST_AUDIBLE_REACTION_KIND = "voice.latency.first_audible_write"
LATENCY_BRAIN_TURN_ACCEPTED_KIND = "voice.latency.brain_turn_accepted"


# Mode legacy : cet outil ne va pas à Core, il est intercepté et transmis à
# l'agent Claude, et le bridge attend son résultat.
#
# Mode continu : plus rien n'est attendu ici. Le travail long appartient à Core
# (Décision 01), qui l'a reçu par `submit_brain_turn()` dès le transcript
# complet ; l'outil rend immédiatement un accusé (voir `_brain_owns_the_request`).
CLAUDE_TOOL = "claude_task"

# Erreurs fournisseur qui ne disent rien d'une panne. `response.cancel` part au
# barge-in, pendant que le haut-parleur joue encore l'audio déjà reçu : si le
# fournisseur a fini de générer entre-temps, il refuse l'annulation. Le son est
# déjà coupé localement, le tour est simplement dégradé (voir
# `_cancel_provider_output`) ; en faire une exception fermerait la session.
BENIGN_PROVIDER_ERRORS = frozenset({"response_cancel_not_active"})

# Erreurs qui perdent une phrase sans condamner la session : une réponse
# demandée pendant qu'une autre génère encore est refusée, la suivante passera.
# `invalid_tool_call_id` (13/09) : le fournisseur refuse le résultat d'un outil,
# typiquement l'accusé de délégation envoyé après l'acceptation durable du job
# par Core. Le job continue et l'annonce passe par le scheduler ; seul cet
# accusé est perdu, ce que `BackBrainDelegationController` tolère déjà.
RECOVERABLE_PROVIDER_ERRORS = frozenset({"conversation_already_has_active_response", "invalid_tool_call_id"})

# Évènements fournisseur rattachés à l'audio qui les précède : ils ne sont
# traités qu'une fois cet audio réellement joué (voir `_consume`).
ORDERED_OUTPUT_EVENTS = frozenset(
    {
        "realtime.output_started",
        "realtime.audio_done",
        "realtime.response_done",
        "realtime.assistant_transcript",
    }
)

# Accusé de réception de surface : réservé aux vraies demandes. « Merci »,
# « d'accord » ou un « oui » de confirmation n'appellent pas de « je m'en
# occupe » — le cerveau y répond directement.


def _optional_text(value: object) -> str | None:
    """Normaliser un identifiant de charge utile : vide et absent se valent."""

    return str(value) if value else None


class ConservativeAddressingClassifier:
    """Ce que la surface croit de l'adressage d'une phrase complète.

    `engaged` dit si l'utilisateur est en conversation avec JARVIS : réveil
    récent, réponse de JARVIS ou demande adressée il y a peu (fenêtre tenue par
    le bridge en mode continu). `None` : pas de fenêtre (mode legacy, un tour
    par appui, toujours engagé).

    - Nom prononcé (« Jarvis » ou « Maestro », décision D8,
      `jarvis/domain/address_name.py`) : adressé, toujours.
    - Pas engagé : incertain. Une phrase captée à côté après des minutes de
      silence part au cerveau avec la marque du doute (Décision 44), sans
      accusé de réception de la surface.
    - Engagé : la forme décide. Question, relance courte, phrase brève, ou
      consigne à l'impératif / à la deuxième personne (« Regarde dans mon
      Drive… », quelle qu'en soit la longueur) : adressé. Une longue phrase à
      la troisième personne reste incertaine — c'est la forme typique d'une
      conversation voisine.
    """

    FOLLOWUPS = ("oui", "non", "yes", "no", "ok", "d'accord", "et ", "mais ", "alors ", "continue", "pourquoi", "comment", "quand", "où", "qui", "quoi")

    def classify(self, text: str, *, active: bool, engaged: bool | None = None) -> AddressingDecision:
        normalized = " ".join(text.casefold().strip().split())
        if not normalized:
            return AddressingDecision.AMBIENT
        if opens_with_address_name(text) or mentions_address_name(text):
            return AddressingDecision.ADDRESSED
        if not active:
            return AddressingDecision.AMBIENT
        if engaged is False:
            return AddressingDecision.UNCERTAIN
        # « euh oui », « bah non » : l'hésitation du début ne change pas la relance.
        body = " ".join(without_leading_fillers(words(text)))
        if (normalized.endswith("?") or normalized.startswith(self.FOLLOWUPS) or body.startswith(self.FOLLOWUPS)
                or len(normalized.split()) <= 8):
            return AddressingDecision.ADDRESSED
        if engaged and looks_like_request(text):
            return AddressingDecision.ADDRESSED
        return AddressingDecision.UNCERTAIN


class SoundDeviceRealtimeAudio:
    """24 kHz mono PCM bridge. Raw audio is memory-only and never persisted.

    Toute la difficulté est la fermeture. `asyncio.to_thread` n'interrompt pas
    le thread qu'il a lancé : annuler la tâche du bridge (F9 pendant que JARVIS
    parle) rend la main immédiatement alors que PortAudio écrit toujours dans le
    flux. Fermer celui-ci à cet instant libère la mémoire sous les pieds de
    PortAudio — c'est une violation d'accès (0xC0000005) qui tue le processus
    sans qu'aucun `except` ne puisse s'exécuter. Le verrou ci-dessous est donc
    la seule chose qui garantit qu'aucun thread n'est dans PortAudio au moment
    où le flux est libéré.

    Comptabilité de lecture (curseur de barge-in, spec §12) : la classe tient le
    compte de ce qui a été joué pour la sortie vocale en cours, exposé par
    `playback_cursor()`. Deux verrous distincts, jamais imbriqués :

    - `_output_lock` sérialise write/start/drain/abort/close du flux PortAudio.
    - `_cursor_lock` protège les seuls compteurs. Il n'est jamais pris pendant
      qu'un thread est à l'intérieur de PortAudio : la boucle d'évènements peut
      donc lire le curseur pendant qu'un bloc de 100 ms s'écrit, sans attendre,
      et l'ordre d'acquisition ne peut pas produire d'interblocage.

    Deux arrêts, pas un : `close()` condamne les deux sens et rend l'objet
    inutilisable, `stop_output()` ne coupe que la parole et laisse le micro
    ouvert (barge-in en mode continu). Tous deux passent par le même
    `_output_lock` avant d'appeler `abort()`.

    Capture en duplex (mode continu) : avec un `CaptureProcessor`, chaque bloc
    du micro passe par l'annulation d'écho et la garde d'écho *dans le thread
    PortAudio*, avant d'atteindre la file d'envoi ; chaque bloc joué lui est
    remis comme référence juste après son écriture, hors de `_output_lock`. Les
    signaux de parole proche remontent sur la boucle par `on_capture_signal`.
    """

    # Budget de découpage des writes, pas une garantie de durée du driver.
    # Une attente native lente conserve son owner et expose cleanup pending.
    OUTPUT_CHUNK_FRAMES = 2400  # 100 ms à 24 kHz, la fréquence de sortie usuelle
    _BYTES_PER_FRAME = 2  # int16 mono

    def __init__(
        self,
        *,
        input_device: int | str | None = None,
        output_device: int | str | None = None,
        sample_rate: int = 24000,
        input_sample_rate: int | None = None,
        output_sample_rate: int | None = None,
        capture: "CaptureProcessor | None" = None,
        device_wait_s: float = 0.25,
        journal: RuntimeJournal | None = None,
        input_source: "Callable[[Callable[..., None]], object] | None" = None,
    ) -> None:
        self.input_device = input_device
        self.output_device = output_device
        # Entrée partagée (mode PRESENTATION, Slice 05). Appelable qui reçoit le
        # callback de forme PortAudio et rend une poignée façon flux
        # (`start`/`stop`/`close`) : `AudioCaptureHub.attach_input`. Posé, cette
        # classe **n'ouvre plus aucun flux d'entrée** — le hub est alors le seul
        # propriétaire physique du micro, et tout le reste (garde d'écho, file
        # d'envoi, comptabilité, fermeture) suit le chemin inchangé. Absent —
        # c'est-à-dire en SIMPLE — rien ne change, pas une ligne.
        self.input_source = input_source
        # Traitement duplex du micro (mode continu) ; absent, le micro part tel
        # quel, exactement comme avant.
        self.capture = capture
        self.device_wait_s = max(0.01, float(device_wait_s))
        self.journal = journal
        self.audio_instance_id = str(uuid.uuid4())
        self._native_tasks: set[asyncio.Task] = set()
        self._start_task: asyncio.Task | None = None
        self._stop_task: asyncio.Task | None = None
        self._close_task: asyncio.Task | None = None
        self._input_close_task: asyncio.Task | None = None
        self._drain_task: asyncio.Task | None = None
        # Live has no provider output-final event. Its checked native drain may
        # outlive the small bridge wait budget, so retain the native operation
        # and the exact epochs it proves for late reconciliation.
        self._live_drain_task: asyncio.Task | None = None
        self._live_drain_epochs: tuple[int, int] | None = None
        self._live_drain_token = 0
        self._completion_task: asyncio.Task | None = None
        self._completion_key = None
        self._released_stream_ids: set[int] = set()
        self._drain_result = None
        self._output_stopped = False
        self._output_unavailable = False
        self._written_parts: dict[object, int] = {}
        self._output_part = None
        self._write_incomplete = False
        # Appelé sur la boucle asyncio pour chaque signal de la capture
        # (`jarvis.audio.duplex.NEAR_END`). Posé par le bridge.
        self.on_capture_signal: Callable[[str], object] | None = None
        # Gain des prochains blocs ; un candidat faible ne le change jamais.
        self._output_gain = 1.0
        self._applied_gain = 1.0
        # Boutons « couper le micro » / « couper le son » de la fenêtre de Maestro (Slice 16,
        # `docs/voice-lifecycle.md` › *Mute buttons*). Tenus par `PersistentVoiceRuntime` et reposés sur chaque
        # nouvel objet audio. Le micro coupé : chaque bloc capté devient du silence AVANT tout traitement (capture
        # duplex, vérificateur du propriétaire, file d'envoi) — Maestro n'entend rien, la séance reste ouverte. Le son
        # coupé : un multiplicateur distinct du gain du barge-in (que `stop_output` remet à 1.0), appliqué dans
        # `_apply_gain` ; le périphérique joue du silence en temps réel, donc curseur de lecture, troncature et fin de
        # parole restent justes.
        self._input_muted = False
        self._output_muted = False
        self._applied_mute = 1.0
        # Les deux sens n'ont pas forcément la même fréquence : OpenAI Realtime
        # travaille en 24 kHz dans les deux sens, Gemini Live veut 16 kHz en
        # entrée et rend 24 kHz. `sample_rate` reste celui de l'entrée, car
        # c'est lui qui sert à convertir des octets capturés en millisecondes.
        self.sample_rate = int(input_sample_rate or sample_rate)
        self.output_sample_rate = int(output_sample_rate or sample_rate)
        self.captured_bytes = 0
        self.sent_bytes = 0
        self.primed_bytes = 0
        # Ce qui est parti (ou part) vers le fournisseur, les dernières
        # secondes seulement, en mémoire : l'audio d'un tour envoyé au cerveau
        # en est extrait pour la preuve locale (`voice_evidence`). Jamais
        # écrit ailleurs, jamais transmis.
        self._recent_input: deque[tuple[float, bytes]] = deque()
        self._recent_input_bytes = 0
        self._last_capture_at: float | None = None
        self._last_near_end_at: float | None = None
        # (instant, trames proches cumulées) des derniers blocs, pour mesurer
        # la part de voix dans la fenêtre glissante `USER_VOICE_WINDOW_S`.
        self._voiced_marks: deque[tuple[float, int]] = deque()
        self._input = None
        self._output = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=64)
        # Un drapeau par bloc en file, dans le même ordre : dit lequel porte le
        # rejeu du propriétaire, que la file n'a pas le droit d'évincer.
        self._queued_replay: deque[bool] = deque()
        #: Rejeux tout de même perdus (file saturée par un autre rejeu) : tracé.
        self.dropped_replays = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._output_lock = threading.Lock()
        self._closing = False
        # Comptabilité de lecture : identité de la sortie en cours et octets
        # remis à PortAudio pour elle. `_output_epoch` change à chaque sortie,
        # ce qui permet d'ignorer une écriture qui se termine après la bascule.
        self._cursor_lock = threading.Lock()
        self._output_epoch = 0
        # Époque de lecture : elle avance à chaque changement de sortie **et** à
        # chaque `stop_output()`. Distincte de `_output_epoch`, qui identifie la
        # sortie à créditer : une interruption doit arrêter l'écriture en vol
        # sans lui retirer les blocs qu'elle a déjà réellement joués.
        self._playback_epoch = 0
        self._output_speech_id: str | None = None
        self._output_id: str | None = None
        self._output_response_id: str | None = None
        self._output_item_id: str | None = None
        self._output_written_bytes = 0
        # Début, dans la sortie, de l'élément audio en cours (voir
        # `set_active_output`).
        self._item_offset_bytes = 0
        self._output_latency_ms = 0.0

    def _device_trace(self, kind: str, *, level: str = "info", **data: object) -> None:
        if self.journal is not None:
            self.journal.emit(kind, "Audio device lifecycle", level=level,
                              data={"audio_instance_id": self.audio_instance_id, **data})

    def _native(self, operation: str, fn, *args, recoverable: bool = False) -> asyncio.Task:
        """Lancer une opération PortAudio hors boucle.

        Un échec coupe la sortie (`_output_unavailable`), sauf si l'opération est
        `recoverable` (drain Live, qui peut courir contre un abort de barge-in :
        flux déjà arrêté). Là, la sortie n'est pas coupée : un abort sérialisé
        remet le flux dans un état connu et rouvre la sortie (`_stop_owned`).
        Sans cela, une seule exception muait la voix pour toute la session
        (poste réel, 13/12/2026 : live-drain/PortAudioError juste après un barge-in).
        """
        task = asyncio.create_task(asyncio.to_thread(fn, *args), name=f"jarvis-audio-{operation}")
        self._native_tasks.add(task)
        def finished(done):
            self._native_tasks.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None:
                recover = recoverable and not self._closing
                if not recover:
                    self._output_unavailable = True
                self._device_trace("audio.native_failed", level="warning" if recover else "error",
                                   code="audio_native_failed", operation=operation,
                                   exception_type=type(error).__name__, recovering=recover)
                if recover:
                    # Personne n'attend cette tâche : on consomme son exception.
                    self._request_output_stop().add_done_callback(
                        lambda t: t.cancelled() or t.exception())
        task.add_done_callback(finished)
        return task

    async def _bounded_device_wait(self, task: asyncio.Task, operation: str) -> bool:
        try:
            await asyncio.wait_for(asyncio.shield(task), self.device_wait_s)
            return True
        except asyncio.TimeoutError:
            self._device_trace("audio.cleanup_pending", level="warning", code="audio_device_pending",
                               operation=operation, cleanup_pending=True)
            return False

    @property
    def cleanup_pending(self) -> bool:
        return any(task is not None and not task.done() for task in (self._close_task, self._stop_task))

    @property
    def device_closed(self) -> bool:
        return (self._closing and self._close_task is not None and self._close_task.done()
                and not self._close_task.cancelled() and self._close_task.exception() is None)

    async def start(self) -> None:
        if self._closing:
            raise RuntimeError("audio_device_closing")
        if self._start_task is None:
            self._start_task = asyncio.create_task(self._open(), name="jarvis-audio-open-owner")
        try:
            await asyncio.shield(self._start_task)
        except asyncio.CancelledError:
            # Opening also survives cancellation: close waits for its owned result.
            await self.close()
            raise

    async def _open(self) -> None:
        try:
            import sounddevice as sd  # type: ignore
        except ImportError as exc:
            raise RuntimeError("Realtime audio requires sounddevice") from exc
        self._loop = asyncio.get_running_loop()

        def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
            del frames, time_info, status
            loop = self._loop
            if loop is None or self._closing:
                return
            raw = bytes(indata)
            if self._input_muted:
                # Micro coupé : la même longueur de silence suit le chemin normal (horloge de la capture, référence
                # d'écho consommée, flux du fournisseur vivant), sans un échantillon de la pièce.
                raw = bytes(len(raw))
            capture = self.capture
            try:
                if capture is None:
                    loop.call_soon_threadsafe(self._enqueue, raw)
                else:
                    try:
                        processed, signals = capture.process(raw)
                    except Exception:
                        # Jamais d'exception dans le callback PortAudio : le
                        # micro repart brut plutôt que de faire tomber le flux.
                        processed, signals = raw, ()
                    loop.call_soon_threadsafe(self._deliver_capture, len(raw), processed, signals)
            except RuntimeError:
                # La boucle se ferme : les derniers blocs n'ont plus de
                # destinataire, et lever ici ferait tomber le flux PortAudio.
                pass

        def open_streams():
            if self.input_source is not None:
                # Capture partagée : aucun `RawInputStream` n'est créé ici, donc
                # aucun second propriétaire du micro n'apparaît. Rien n'est
                # inscrit au registre de `input_ownership` — c'est le hub qui y
                # figure, une fois.
                input_stream = self.input_source(callback)
            else:
                input_stream = sd.RawInputStream(samplerate=self.sample_rate, channels=1, dtype="int16", device=self.input_device, blocksize=1200, callback=callback)
                register_input_stream(OWNER_REALTIME_AUDIO, input_stream, label=str(self.input_device))
            self._input = input_stream  # Ownership begins at creation, even if start/cleanup fails.
            output_stream = None
            try:
                output_stream = sd.RawOutputStream(samplerate=self.output_sample_rate, channels=1, dtype="int16", device=self.output_device)
                self._output = output_stream
                input_stream.start(); output_stream.start()
            except Exception:
                self._shutdown(input_stream, output_stream)
                raise
            return input_stream, output_stream

        try:
            # L'ouverture PortAudio coûte plusieurs centaines de millisecondes :
            # la laisser sur la boucle gèle le clavier et les signaux visuels.
            self._input, self._output = await asyncio.shield(self._native("open", open_streams))
            with self._cursor_lock:
                self._output_latency_ms = self._stream_latency_ms()
        except Exception as exc:
            raise RuntimeError(f"Impossible d'ouvrir les périphériques audio Voice: {type(exc).__name__}") from exc

    def _deliver_capture(self, captured: int, processed: bytes, signals: tuple[str, ...]) -> None:
        """Remettre sur la boucle un bloc traité par la capture duplex."""

        self.captured_bytes += captured
        self._last_capture_at = time.monotonic()
        if getattr(self.capture, "near_end_observed", False):
            self._last_near_end_at = self._last_capture_at
        if self._sustained_voice(self._last_capture_at):
            self._last_near_end_at = self._last_capture_at
            signals = (*signals, USER_VOICE_SIGNAL)
        if processed:
            # Le bloc qui porte un rejeu contient un début de phrase que la
            # capture a déjà marqué envoyé (`_sent_until`) : personne ne le
            # réoffrira, la file n'a donc pas le droit de l'évincer.
            if self._put_input(processed, replay=OWNER_REPLAY_SIGNAL in signals):
                signals = (*signals, OWNER_REPLAY_DROPPED_SIGNAL)
        callback = self.on_capture_signal
        if callback is not None:
            for signal in signals:
                callback(signal)
        self._trace_echo_alignment()

    #: Voix « confirmée » : au moins `USER_VOICE_MIN_FRAMES` trames de 10 ms
    #: proches dans les `USER_VOICE_WINDOW_S` dernières secondes. 70 % de la
    #: fenêtre : une parole y arrive, une frappe ou un objet posé non.
    USER_VOICE_WINDOW_S = 0.5
    USER_VOICE_MIN_FRAMES = 35

    def _sustained_voice(self, now: float) -> bool:
        voiced = getattr(self.capture, "voiced_frames", None)
        if type(voiced) is not int:
            return False
        marks = self._voiced_marks
        if marks and voiced < marks[-1][1]:
            marks.clear()
        marks.append((now, voiced))
        while len(marks) > 1 and now - marks[1][0] >= self.USER_VOICE_WINDOW_S:
            marks.popleft()
        return voiced - marks[0][1] >= self.USER_VOICE_MIN_FRAMES

    def _trace_echo_alignment(self) -> None:
        """Journaliser l'avance de la référence sur l'écho, quand elle change.

        L'avance mesurée est le paramètre dont dépend toute l'annulation :
        au-dessus de 25 ms AEC3 retire 50 dB d'écho, en dessous il n'en retire
        que 10 (`docs/fixes/voice-duplex-bluetooth/`). Une enceinte Bluetooth
        ajoute 150 à 300 ms au tampon du périphérique, et la faire apparaître
        à côté de la latence que le pilote déclare est la seule façon de
        distinguer un annuleur en panne d'une liaison qui ment.
        """

        take = getattr(self.capture, "take_alignments", None)
        if take is None:
            return
        for alignment in take():
            self._device_trace("voice.echo_alignment",
                               device_latency_ms=self._output_latency_ms,
                               **alignment.as_data())

    # -- garde d'écho : état lu par le bridge ---------------------------------

    @property
    def echo_guard_open(self) -> bool:
        """Le fournisseur entend-il le micro ? Toujours vrai sans capture duplex."""

        return self.capture is None or self.capture.gate_open

    @property
    def has_echo_guard(self) -> bool:
        return self.capture is not None

    @property
    def far_end_recent(self) -> bool:
        """JARVIS parle, ou vient de se taire (écho encore possible dans la pièce)."""

        return self.capture is not None and self.capture.far_recent

    def release_near_end(self, *, learn: bool = True) -> None:
        """Refermer la garde : la parole locale n'a pas été confirmée."""

        if self.capture is not None:
            self.capture.release_near_end(learn=learn)

    def near_end_diagnostics(self) -> dict[str, object] | None:
        """Niveaux du détecteur de parole proche, ou None sans capture duplex.

        Scalaires en dB, destinés à la trace : sans eux, un faux barge-in sur
        haut-parleurs ne s'explique qu'en devinant.
        """

        snapshot = getattr(self.capture, "near_end_diagnostics", None)
        return snapshot().as_data() if snapshot is not None else None

    @property
    def near_end_frame_counters(self) -> tuple[int, int] | None:
        """(trames intégrées, trames « proches ») depuis le début, ou None.

        None sans capture duplex : le bridge n'a alors aucune preuve locale à
        exiger et s'en remet au VAD du fournisseur, comme avant le 18/09/2026.
        Les deux compteurs vont ensemble : le premier figé signifie que la
        capture ne tourne pas, ce qui ne prouve pas que l'utilisateur se tait.
        """

        processed = getattr(self.capture, "processed_frames", None)
        voiced = getattr(self.capture, "voiced_frames", None)
        if not isinstance(processed, int) or not isinstance(voiced, int):
            return None
        return processed, voiced

    # -- Solo Owner : flux ouvert par le propriétaire (tâche 06) -------------

    @property
    def owner_gate_supported(self) -> bool:
        """La capture connaît-elle la garde du propriétaire ? (sans dire si elle l'accepte)."""

        return getattr(self.capture, "set_owner_gate", None) is not None

    def set_owner_gate(self, enabled: bool) -> bool:
        """Confier la garde de la capture au propriétaire ; False si elle ne sait pas rejouer."""

        setter = getattr(self.capture, "set_owner_gate", None)
        if setter is None:
            return False
        return bool(setter(enabled))

    def open_owner_flow(self, owner_onset_ms: int, *, candidate_onset_ms: int | None = None) -> None:
        """Rejouer le préfixe non envoyé du propriétaire, puis le direct (voir `CaptureProcessor`).

        Le rejeu suit le chemin de tout bloc capturé — `_deliver_capture`,
        file d'envoi, `pump_input` — jamais la lecture : il part derrière ce
        qui a déjà été envoyé, devant le direct.
        """

        opener = getattr(self.capture, "open_owner_flow", None)
        if opener is not None:
            opener(owner_onset_ms, candidate_onset_ms=candidate_onset_ms)

    def close_owner_flow(self) -> None:
        closer = getattr(self.capture, "close_owner_flow", None)
        if closer is not None:
            closer()

    def take_owner_replays(self) -> tuple[object, ...]:
        take = getattr(self.capture, "take_owner_replays", None)
        return tuple(take()) if take is not None else ()

    def set_output_gain(self, gain: float) -> None:
        """Gain des prochains blocs joués (1.0 = normal)."""

        self._output_gain = max(0.0, min(1.0, float(gain)))

    @property
    def input_muted(self) -> bool:
        return self._input_muted

    @property
    def output_muted(self) -> bool:
        return self._output_muted

    def set_input_muted(self, muted: bool) -> None:
        """Couper / rendre le micro (bouton de la fenêtre). Lu par le thread PortAudio au bloc suivant.

        Coupé : la mémoire de la voix proche est oubliée tout de suite (sinon `input_speech_active` resterait vrai
        `NEAR_END_HOLD_S` et tiendrait la séance sur une voix que Maestro n'entend plus) et la garde d'écho est
        refermée sans apprendre.
        """

        muted = bool(muted)
        if muted == self._input_muted:
            return
        self._input_muted = muted
        if muted:
            self._last_near_end_at = None
            self._voiced_marks.clear()
            self.release_near_end(learn=False)

    def set_output_muted(self, muted: bool) -> None:
        """Couper / rendre le son de Maestro (bouton de la fenêtre), en rampe sur le bloc suivant."""

        self._output_muted = bool(muted)

    def _apply_gain(self, block: bytes) -> bytes:
        """Appliquer le gain courant et la coupure du son, en rampe sur le bloc pour éviter un clic.

        Seul un gain réduit (barge-in) rend l'écriture incomplète : le son coupé joue la parole entière, en silence,
        et sa fin se prouve comme d'habitude.
        """

        target, start = self._output_gain, self._applied_gain
        self._applied_gain = target
        mute_target, mute_start = (0.0 if self._output_muted else 1.0), self._applied_mute
        self._applied_mute = mute_target
        if target == 1.0 and start == 1.0 and mute_target == 1.0 and mute_start == 1.0:
            return block
        if target != 1.0 or start != 1.0:
            self._write_incomplete = True  # Includes a recovery ramp from reduced gain.
        import numpy as np

        samples = np.frombuffer(block, dtype=np.int16).astype(np.float32)
        ramp = np.linspace(start, target, num=len(samples), dtype=np.float32) if start != target else target
        if mute_start != mute_target:
            ramp = ramp * np.linspace(mute_start, mute_target, num=len(samples), dtype=np.float32)
        elif mute_target == 0.0:
            ramp = ramp * 0.0
        return np.clip(samples * ramp, -32768, 32767).astype(np.int16).tobytes()

    #: Plafond de la parole d'IDLE amorcée (`prime_input`), en secondes : la file d'envoi tient 64 blocs
    #: et le direct doit pouvoir la rejoindre.
    PRIMED_INPUT_MAX_S = 6.0
    PRIMED_BLOCK_S = 0.2

    def prime_input(self, pcm: bytes, sample_rate: int) -> float:
        """Mettre en tête de la file d'envoi la parole captée avant l'ouverture (pré-roll d'IDLE).

        Le micro local de repos a entendu l'utilisateur commencer à parler pendant que la
        séance se rouvrait ; ces premiers mots partent vers le fournisseur avant le direct,
        dans l'ordre, sans traitement duplex (la séance n'a pas encore de sortie à annuler).
        À appeler avant `start()`. Rend la durée amorcée, en secondes (les plus récentes
        si le tampon dépasse `PRIMED_INPUT_MAX_S`). Rien n'est persisté.
        """

        sample_rate = int(sample_rate)
        if not pcm or sample_rate <= 0:
            return 0.0
        if sample_rate != self.sample_rate:
            from jarvis.audio.resampling import StreamingPcm16Resampler

            pcm = StreamingPcm16Resampler(source_rate=sample_rate, target_rate=self.sample_rate).process(pcm)
        keep = int(self.PRIMED_INPUT_MAX_S * self.sample_rate) * 2
        pcm = pcm[-keep:]
        pcm = pcm[len(pcm) % 2:]
        block = max(2, int(self.PRIMED_BLOCK_S * self.sample_rate) * 2)
        for offset in range(0, len(pcm), block):
            self._put_input(pcm[offset:offset + block])
        self.primed_bytes += len(pcm)
        return len(pcm) / 2 / self.sample_rate

    def _enqueue(self, raw: bytes) -> None:
        self.captured_bytes += len(raw)
        self._last_capture_at = time.monotonic()
        self._put_input(raw)

    @property
    def input_evidence_available(self) -> bool:
        """The input device is open and callbacks are still arriving."""
        observed = self._last_capture_at
        return bool(
            self.capture is not None and self._input is not None
            and not self._closing and not self.cleanup_pending
            and observed is not None and time.monotonic() - observed <= 2.5
        )

    #: Une hésitation (« euh… ») ou une respiration au milieu d'un monologue
    #: dure plus que le maintien du détecteur (250 ms). Sans cette mémoire, le
    #: délai d'inactivité qui tombait sur une pause coupait la session en
    #: pleine phrase : le fil Live n'émet pas de `speech_started` à relire.
    NEAR_END_HOLD_S = 3.0

    @property
    def input_speech_active(self) -> bool:
        if self.capture is None:
            return False
        if getattr(self.capture, "near_end_observed", False):
            return True
        heard = self._last_near_end_at
        return heard is not None and time.monotonic() - heard <= self.NEAR_END_HOLD_S

    @property
    def output_evidence_available(self) -> bool:
        return bool(
            self._output is not None and not self._closing
            and not self._output_unavailable and not self.cleanup_pending
        )

    #: Mémoire de l'entrée récente (preuve d'un tour envoyé) : au plus tant de secondes.
    RECENT_INPUT_S = 40.0

    def _remember_input(self, raw: bytes) -> None:
        if not raw:
            return
        self._recent_input.append((time.monotonic(), bytes(raw)))
        self._recent_input_bytes += len(raw)
        limit = int(self.RECENT_INPUT_S * self.sample_rate) * 2
        while self._recent_input and self._recent_input_bytes > limit:
            self._recent_input_bytes -= len(self._recent_input.popleft()[1])

    def recent_input(self, since: float, until: float | None = None) -> bytes:
        """L'entrée (PCM 16 bits mono, `sample_rate`) reçue entre deux instants `time.monotonic()`."""

        return b"".join(block for at, block in self._recent_input
                        if at >= since and (until is None or at <= until))

    def _put_input(self, raw: bytes, *, replay: bool = False) -> bool:
        """Mettre un bloc capté en file d'envoi ; rend True si un rejeu a été perdu.

        File pleine (envoi fournisseur bloqué) : on écarte le plus ancien, comme
        avant — sauf si c'est un rejeu du propriétaire. Celui-là ne peut pas être
        réoffert, alors on écarte plutôt le bloc en direct qui arrive : mieux
        vaut perdre la fin d'une phrase que son début (tâche 06).
        """

        if raw is not None:
            self._remember_input(raw)
        if self._queue.full():
            if self._queued_replay and self._queued_replay[0] and not replay:
                return False
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            else:
                if self._queued_replay and self._queued_replay.popleft():
                    # Deux rejeux coincés derrière un envoi bloqué : très
                    # improbable, mais jamais silencieux (spec §3).
                    self.dropped_replays += 1
                    self._queue.put_nowait(raw)
                    self._queued_replay.append(replay)
                    return True
        self._queue.put_nowait(raw)
        self._queued_replay.append(replay)
        return False

    async def pump_input(self, session: RealtimeSession) -> None:
        while True:
            raw = await self._queue.get()
            if self._queued_replay:
                self._queued_replay.popleft()
            if raw is None:
                return
            await session.send_audio(raw)
            self.sent_bytes += len(raw)

    async def stop_input(self) -> None:
        if self._start_task is not None:
            await asyncio.gather(asyncio.shield(self._start_task), return_exceptions=True)
        stream = self._input
        if stream is not None and id(stream) not in self._released_stream_ids and (self._input_close_task is None or self._input_close_task.done()):
            self._input_close_task = self._native("input-close", self._shutdown_stream, stream, False)
        if self._input_close_task is not None:
            try:
                await asyncio.shield(self._input_close_task)
            finally:
                if stream is not None and id(stream) in self._released_stream_ids and self._input is stream:
                    self._input = None
        # PortAudio has stopped, but its final thread callbacks may still be
        # scheduled on this loop. Enqueue them before the end-of-input marker.
        await asyncio.sleep(0)
        await self._queue.put(None)
        self._queued_replay.append(False)

    def set_active_output(
        self,
        *,
        speech_id: str | None = None,
        output_id: str | None = None,
        response_id: str | None = None,
        item_id: str | None = None,
        content_index: int | None = None,
        output_index: int | None = None,
    ) -> None:
        """Déclarer la sortie vocale à laquelle la comptabilité s'applique.

        Prévu pour être appelé aussi souvent que nécessaire : les identifiants
        d'une sortie n'arrivent pas tous ensemble — `item_id` n'existe qu'à
        partir de `response.output_item.added`, après l'ouverture de la sortie.
        Tant que la sortie ne change pas, cet appel ne fait que compléter ce qui
        manque ; le compteur n'est remis à zéro que sur un vrai changement, pour
        qu'aucune milliseconde d'une réponse ne soit attribuée à la suivante.

        Une sortie sans aucun identifiant (Gemini Live n'en émet pas,
        Décision 21) ne déclare rien : le curseur reste indisponible.

        Une même réponse peut porter plusieurs éléments audio — le modèle a
        par exemple ajouté un préambule avant le texte à lire. La troncature
        vise un élément et se compte depuis *son* début : quand l'élément change
        au sein d'une sortie, on retient où il commence.
        """

        identity = output_id or speech_id
        with self._cursor_lock:
            part = VoiceAudioPart(item_id, content_index, output_index) if item_id and type(content_index) is int else None
            current = self._output_id or self._output_speech_id
            if identity and identity != current:
                self._output_epoch += 1
                self._playback_epoch += 1
                self._output_written_bytes = 0
                self._written_parts = {}
                self._output_part = part
                self._write_incomplete = False
                self._drain_result = None
                self._item_offset_bytes = 0
                self._output_speech_id = speech_id or None
                self._output_id = output_id or None
                self._output_response_id = response_id or None
                self._output_item_id = item_id or None
                self._output_latency_ms = self._stream_latency_ms()
                return
            self._output_speech_id = self._output_speech_id or speech_id or None
            self._output_id = self._output_id or output_id or None
            self._output_response_id = self._output_response_id or response_id or None
            previous_part = self._output_part
            self._output_part = part
            if item_id and self._output_item_id and (item_id != self._output_item_id or
                    (part is not None and previous_part is not None and part != previous_part)):
                # Élément suivant de la même réponse : il commence ici.
                self._item_offset_bytes = self._output_written_bytes
                self._output_item_id = item_id
            else:
                self._output_item_id = self._output_item_id or item_id or None

    def playback_cursor(self) -> PlaybackCursor | None:
        """Ce que l'utilisateur a réellement entendu de la sortie en cours.

        Rend `None` tant qu'aucune sortie n'a été déclarée : il n'y aurait
        alors rien à tronquer côté fournisseur. Quand la sortie n'a pas été
        demandée par un `SpeechRequest` de Core — un réflexe de surface déclenché
        par le VAD serveur —, l'identifiant local de sortie tient lieu
        d'identité ; il est opaque pour Core, et l'adaptateur résout de toute
        façon les identifiants fournisseur en premier.
        """

        with self._cursor_lock:
            speech_id = self._output_speech_id or self._output_id
            if not speech_id:
                return None
            item_start_ms = self._item_offset_bytes * 1000.0 / (self.output_sample_rate * self._BYTES_PER_FRAME)
            return PlaybackCursor(
                speech_id=speech_id,
                played_ms=max(0, int(self._played_ms_locked() - item_start_ms)),
                provider_response_id=self._output_response_id,
                provider_item_id=self._output_item_id,
                content_index=self._output_part.content_index if self._output_part is not None else None,
            )

    @property
    def written_output_ms(self) -> int:
        """Millisecondes remises à PortAudio pour la sortie en cours.

        Ce n'est *pas* ce qui a été entendu : au retour de `write()`, l'audio
        est dans le tampon du périphérique, pas encore dans les haut-parleurs.
        """

        with self._cursor_lock:
            return int(self._written_ms_locked())

    @property
    def played_output_ms(self) -> int:
        """Estimation conservatrice : durée écrite moins latence déclarée.

        Ce curseur aide la troncature ; ni une latence nulle/mal renseignée ni
        un retour de write ne constituent une preuve de lecture complète.
        Les mots partiellement entendus restent inconnus. Seul complete_output
        certifie les octets au terme d'un drain checked avec identité intacte.
        """

        with self._cursor_lock:
            return self._played_ms_locked()

    def _written_ms_locked(self) -> float:
        return self._output_written_bytes * 1000.0 / (self.output_sample_rate * self._BYTES_PER_FRAME)

    def _played_ms_locked(self) -> int:
        return max(0, int(self._written_ms_locked() - self._output_latency_ms))

    def _stream_latency_ms(self) -> float:
        """Durée du tampon de sortie annoncée par le flux, en millisecondes.

        Simple lecture d'attribut : `sounddevice` mémorise la latence à
        l'ouverture du flux, donc rien n'entre ici dans PortAudio et le verrou
        de flux n'est pas requis. La valeur est mémorisée pour rester lisible
        après `close()`, qui a déjà lâché le flux quand 09c lit le curseur.
        """

        latency = getattr(self._output, "latency", None)
        if isinstance(latency, (tuple, list)):
            latency = latency[-1] if latency else None
        try:
            return max(0.0, float(latency) * 1000.0)
        except (TypeError, ValueError):
            # Un flux muet sur sa latence n'est pas une panne : voir le sens de
            # l'erreur documenté sur `played_output_ms`.
            return 0.0

    def _credit_written(self, epoch: int, size: int, part: VoiceAudioPart | None = None) -> None:
        with self._cursor_lock:
            if epoch != self._output_epoch:
                # La sortie a changé pendant l'écriture : ces octets
                # appartiennent à la précédente, surtout pas à la nouvelle.
                return
            self._output_written_bytes += size
            if part is None:
                self._write_incomplete = True
            else:
                self._written_parts[part] = self._written_parts.get(part, 0) + size

    async def play_b64(self, value: str) -> bool:
        return await self.play_b64_guarded(value, None)

    async def play_b64_guarded(self, value: str, admission: OutputAdmission | None) -> bool:
        if not value:
            return False
        if (self._closing or self._output_unavailable or self.cleanup_pending
                or (self._start_task is not None and not self._start_task.done())
                or (self._drain_task is not None and not self._drain_task.done())):
            return False  # Quarantine before a worker can wait on a stuck native lock.
        # Époques figées sur la boucle, *avant* de passer au thread : si un
        # `stop_output()` survient entre-temps, le thread doit voir que ce bloc
        # appartient au passé. Les lire au démarrage du thread laissait jouer
        # un bloc entier après la coupure.
        with self._cursor_lock:
            epochs = (self._output_epoch, self._playback_epoch)
            part = self._output_part
        return await asyncio.shield(self._native("write", self._write_output, base64.b64decode(value), epochs, admission, part))

    async def wait_output_ready(self, admission: OutputAdmission | None) -> bool:
        """Wait behind an in-flight device operation, then recheck output ownership.

        This remains a preflight check: the writer repeats every check immediately
        before the native write. It lets the event-loop callback avoid announcing
        speech for an output invalidated while it waited for the device lock.
        """
        if (self._closing or self._output_unavailable or self.cleanup_pending
                or (self._start_task is not None and not self._start_task.done())
                or (self._drain_task is not None and not self._drain_task.done())):
            return False
        with self._cursor_lock:
            playback_epoch = self._playback_epoch
        return await asyncio.shield(
            self._native("prewrite", self._output_ready, playback_epoch, admission)
        )

    def _output_ready(self, playback_epoch: int, admission: OutputAdmission | None) -> bool:
        with self._output_lock:
            return bool(
                self._output is not None
                and not self._closing
                and not self._output_unavailable
                and not self.cleanup_pending
                and playback_epoch == self._playback_epoch
                and (admission is None or admission.can_write())
            )

    def _write_output(self, pcm: bytes, epochs: tuple[int, int] | None = None, admission: OutputAdmission | None = None,
                      part: VoiceAudioPart | None = None) -> bool:
        """Écrire la réponse par blocs, verrou tenu.

        Ce thread survit à l'annulation de la tâche qui l'a lancé : le verrou
        est ce qui empêche `close()` de libérer le flux pendant qu'il écrit.

        La comptabilité est volontairement hors de la section critique : un bloc
        n'est crédité qu'une fois `write()` revenu et le verrou de flux relâché.
        Un bloc abandonné parce que le flux se ferme n'est donc jamais compté.

        L'époque de lecture est relue à chaque bloc, sans verrou : `_cursor_lock`
        ne doit jamais être pris à l'intérieur de `_output_lock` (les deux
        verrous ne s'imbriquent pas), et la lecture d'un entier est de toute
        façon indivisible. Qu'elle ait changé signifie que cette écriture ne
        vaut plus — sortie suivante, ou `stop_output()` — et elle s'arrête au
        bloc suivant sans jamais couper un `write()` en cours.
        """
        step = self.OUTPUT_CHUNK_FRAMES * self._BYTES_PER_FRAME
        if epochs is None:
            with self._cursor_lock:
                epochs = (self._output_epoch, self._playback_epoch)
        epoch, playback_epoch = epochs
        capture = self.capture
        wrote = False
        for offset in range(0, len(pcm), step):
            block = self._apply_gain(pcm[offset:offset + step])
            with self._output_lock:
                stream = self._output
                if stream is None or self._closing or self._output_unavailable or playback_epoch != self._playback_epoch or self.cleanup_pending:
                    return wrote
                if admission is not None and admission.state is OutputAdmissionState.INVALIDATED:
                    return wrote
                try:
                    if self._output_stopped:
                        stream.start()
                        self._output_stopped = False
                    # A slow native start may outlive Stop or the preamble TTL.
                    # Admission remains immediately before the first real write.
                    if self._closing or playback_epoch != self._playback_epoch or self.cleanup_pending or self._output_unavailable:
                        return wrote
                    if admission is not None and not admission.begin_write():
                        return wrote
                    stream.write(block)
                except BaseException:
                    if admission is not None:
                        admission.finish_write(succeeded=False)
                    raise
                if admission is not None:
                    admission.finish_write(succeeded=True)
                wrote = True
            self._credit_written(epoch, len(block), part)
            if capture is not None and playback_epoch == self._playback_epoch:
                # Ce qui vient d'entrer dans le tampon du périphérique sera
                # entendu, donc renverra de l'écho : l'annuleur doit le savoir.
                # Coupé entre-temps, `abort()` l'a jeté : il ne sera jamais
                # entendu, et le compter ferait croire que JARVIS parle encore.
                capture.push_reference(block)
        return wrote

    def _invalidate_output(self) -> None:
        with self._cursor_lock:
            self._playback_epoch += 1
            self._write_incomplete = True
            self._drain_result = None

    async def complete_output(self, manifest: VoicePlaybackManifest) -> VoiceDevicePlaybackProof:
        key = (manifest, self._output_epoch, self._playback_epoch)
        if self._completion_task is not None and self._completion_key != key and not self._completion_task.done():
            raise RuntimeError("audio_drain_already_pending")
        if self._completion_task is None or self._completion_key != key:
            self._completion_key = key
            self._completion_task = asyncio.create_task(self._complete_output(manifest), name="jarvis-audio-drain-owner")
        try:
            return await asyncio.shield(self._completion_task)
        except asyncio.CancelledError:
            self._invalidate_output()
            self._output_unavailable = True
            self._request_output_stop()
            raise

    async def _complete_output(self, manifest: VoicePlaybackManifest) -> VoiceDevicePlaybackProof:
        """Checked, all-byte drain at the player's completed-generation fence."""
        with self._cursor_lock:
            epochs = (self._output_epoch, self._playback_epoch)
            actual_parts = tuple(VoiceAudioPartExtent(part, size) for part, size in self._written_parts.items())
            parts = actual_parts or tuple(VoiceAudioPartExtent(extent.part, 0) for extent in manifest.parts)
            written = sum(part.byte_count for part in parts)
            eligible = (not self._closing and not self._output_unavailable and not self.cleanup_pending
                        and not self._write_incomplete and self._output_id == manifest.output_id
                        and self._output_response_id == manifest.provider_response_id
                        and parts == manifest.parts and written == manifest.received_bytes
                        and written == self._output_written_bytes)
        stream = self._output
        operation_id = str(uuid.uuid4())
        status = VoiceDevicePlaybackStatus.STALE
        started = time.monotonic()
        fields = dict(session_id=manifest.session_id, output_id=manifest.output_id,
                      provider_response_id=manifest.provider_response_id,
                      audio_instance_id=self.audio_instance_id, output_epoch=epochs[0],
                      playback_epoch=epochs[1], operation_id=operation_id,
                      parts=parts, written_bytes=written)
        if eligible and stream is not None:
            self._device_trace("audio.drain_requested", session_id=manifest.session_id,
                               operation_id=operation_id, output_id=manifest.output_id,
                               output_epoch=epochs[0], playback_epoch=epochs[1], written_bytes=written,
                               part_count=len(parts))
            self._drain_task = self._native("drain", self._checked_drain, stream, epochs)
            try:
                complete = await self._bounded_device_wait(self._drain_task, "drain")
                if not complete:
                    self._invalidate_output()
                    self._output_unavailable = True
                    status = VoiceDevicePlaybackStatus.UNKNOWN
                    # Serialized abort follows the owned native stop; no new stream.
                    self._request_output_stop()
                elif self._drain_task.result() and not self._closing and epochs == (self._output_epoch, self._playback_epoch):
                    status = VoiceDevicePlaybackStatus.COMPLETE
            except asyncio.CancelledError:
                self._invalidate_output()
                self._output_unavailable = True
                self._request_output_stop()
                raise
            except Exception:
                self._invalidate_output()
                self._output_unavailable = True
                status = VoiceDevicePlaybackStatus.FAILED
                self._request_output_stop()
        result = VoiceDevicePlaybackProof(status=status, confirmed_bytes=written if status is VoiceDevicePlaybackStatus.COMPLETE else 0, **fields)
        self._drain_result = result
        self._device_trace("audio.drain_result", level="error" if status is VoiceDevicePlaybackStatus.FAILED else "info",
                           session_id=manifest.session_id, code=f"audio_drain_{status.value}",
                           operation_id=operation_id, output_id=manifest.output_id,
                           output_epoch=epochs[0], playback_epoch=epochs[1], written_bytes=written,
                           confirmed_bytes=result.confirmed_bytes, status=status.value,
                           elapsed_ms=round((time.monotonic() - started) * 1000, 3), cleanup_pending=self.cleanup_pending)
        return result

    def _checked_drain(self, stream, epochs: tuple[int, int]) -> bool:
        with self._output_lock:
            if self._output is not stream or self._closing or epochs != (self._output_epoch, self._playback_epoch):
                return False
            try:
                stream.stop(ignore_errors=False)
            except Exception as exc:
                # Flux déjà arrêté/abandonné par un barge-in concurrent : l'état visé est atteint.
                if not _is_stream_already_stopped(exc):
                    raise
            self._output_stopped = True
            return True

    async def confirm_live_output_quiescence(self) -> bool:
        """Drain the native buffer without claiming text or provider finality."""
        stream = self._output
        with self._cursor_lock:
            epochs = (self._output_epoch, self._playback_epoch)
            eligible = (
                stream is not None and not self._closing
                and not self._output_unavailable and not self.cleanup_pending
            )
        if not eligible:
            return False
        self._live_drain_token += 1
        token = self._live_drain_token
        task = self._native("live-drain", self._checked_drain, stream, epochs, recoverable=True)
        self._live_drain_task = task
        self._live_drain_epochs = epochs
        try:
            completed = await self._bounded_device_wait(task, "live-drain")
            return bool(
                completed and token == self._live_drain_token
                and task.result() and not self._closing
                and epochs == (self._output_epoch, self._playback_epoch)
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Récupération déjà demandée par `_native` (abort + réouverture paresseuse).
            return False

    @property
    def live_output_drain_token(self) -> int | None:
        """Identity of the most recent owned Live drain, if one was started."""

        return self._live_drain_token if self._live_drain_task is not None else None

    async def wait_live_output_quiescence(self, token: int) -> bool:
        """Reconcile one late Live drain without issuing another native stop."""

        if type(token) is not int or token != self._live_drain_token:
            return False
        task = self._live_drain_task
        epochs = self._live_drain_epochs
        if task is None or epochs is None:
            return False
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Récupération déjà demandée par `_native` (abort + réouverture paresseuse).
            return False
        return bool(
            result and token == self._live_drain_token and not self._closing
            and epochs == (self._output_epoch, self._playback_epoch)
        )

    def _request_output_stop(self) -> asyncio.Task:
        if self._stop_task is None or self._stop_task.done():
            self._stop_task = asyncio.create_task(self._stop_owned(), name="jarvis-audio-stop-owner")
        return self._stop_task

    async def stop_output(self) -> bool:
        """Invalidate immediately; false means native cleanup still owns output.

        Un refus du pilote ne remonte pas : la sortie est déjà invalidée et
        `_native` l'a marquée indisponible. L'appelant lit ce faux comme un
        nettoyage en attente, exactement comme une deadline dépassée. Laisser
        l'exception traverser tuerait la session vocale entière au moment
        précis où l'utilisateur coupe la parole (poste réel, 18/09/2026).
        """
        self._invalidate_output()
        task = self._request_output_stop()
        try:
            completed = await self._bounded_device_wait(task, "stop")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._device_trace("audio.stop_failed", level="error", code="audio_stop_failed",
                               operation="stop", exception_type=type(exc).__name__, cleanup_pending=True)
            return False
        return bool(task.result()) if completed else False

    async def _stop_owned(self) -> bool:
        if self._start_task is not None:
            await asyncio.gather(asyncio.shield(self._start_task), return_exceptions=True)
        was_unavailable = self._output_unavailable
        try:
            stopped = await asyncio.shield(self._native("abort", self._abort_output))
        except Exception as exc:
            # Irrécupérable : la sortie reste coupée, mais jamais en silence.
            self._device_trace("audio.output_lost", level="error", code="audio_output_lost",
                               operation="abort", exception_type=type(exc).__name__)
            raise
        if not stopped:
            return False
        if self.capture is not None:
            self.capture.clear_reference()
        self._output_gain = 1.0
        if not self._closing:
            self._output_unavailable = False
        self._device_trace("audio.output_stopped", cleanup_pending=False)
        if was_unavailable and not self._closing:
            self._device_trace("audio.output_recovered", code="audio_output_recovered",
                               cleanup_pending=False)
        return True

    def _abort_output(self) -> bool:
        with self._output_lock:
            stream = self._output
            if stream is None:
                return True
            if self._closing:
                return False
            if not self._output_stopped:
                try:
                    stream.abort(ignore_errors=False)
                except Exception as exc:
                    # Le flux peut s'être arrêté entre la lecture du drapeau et
                    # l'abort (drain Live, fin de bloc) : PortAudio refuse alors
                    # avec paStreamIsStopped, alors que l'état visé est atteint.
                    if not _is_stream_already_stopped(exc):
                        raise
            self._output_stopped = True  # Next valid write starts lazily.
            return True

    async def close(self) -> bool:
        """Bounded application wait; the owned task retains every native pointer."""
        if not self._closing:
            self._closing = True
            self._invalidate_output()
        if self._close_task is None or (self._close_task.done() and not self.device_closed):
            self._close_task = asyncio.create_task(self._close_owned(), name="jarvis-audio-close-owner")
        return await self._bounded_device_wait(self._close_task, "close")

    async def _close_owned(self) -> None:
        if self._start_task is not None:
            await asyncio.gather(asyncio.shield(self._start_task), return_exceptions=True)
        input_error = None
        if self._input_close_task is not None:
            await asyncio.gather(asyncio.shield(self._input_close_task), return_exceptions=True)
            if self._input is not None and id(self._input) in self._released_stream_ids:
                self._input = None
        if self._input is not None:
            try:
                await asyncio.shield(self._native("input-close", self._shutdown_stream, self._input, False))
            except Exception as exc:
                input_error = exc
            finally:
                if id(self._input) in self._released_stream_ids:
                    self._input = None
        # Stop/close and outstanding writes/drain retain their tasks independently
        # of a cancelled bridge. Closing forbids admission of any new write.
        if self._stop_task is not None:
            await asyncio.gather(asyncio.shield(self._stop_task), return_exceptions=True)
        if self._native_tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._native_tasks)), return_exceptions=True)
        await asyncio.shield(self._native("close", self._shutdown, self._input, self._output))
        self._input = self._output = None
        if input_error is not None:
            raise input_error
        self._device_trace("audio.device_closed", cleanup_pending=False)

    def _shutdown(self, input_stream, output_stream) -> None:
        errors = []
        if input_stream is not None:
            try:
                self._shutdown_stream(input_stream, abort=False)
            except Exception as exc:
                errors.append(exc)
            finally:
                if id(input_stream) in self._released_stream_ids and self._input is input_stream:
                    self._input = None
        if output_stream is not None:
            with self._output_lock:
                try:
                    self._shutdown_stream(output_stream, abort=True)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    if id(output_stream) in self._released_stream_ids and self._output is output_stream:
                        self._output = None
        if errors:
            raise RuntimeError("audio_device_close_failed") from errors[0]

    def _shutdown_stream(self, stream, abort: bool) -> None:
        failure = None
        try:
            stream.abort(ignore_errors=False) if abort else stream.stop(ignore_errors=False)
        except Exception as exc:
            # Un barge-in (`_abort_output`) laisse la sortie arrêtée mais encore
            # possédée : PortAudio refuse alors le second abort avec
            # paStreamIsStopped. L'état visé est atteint, seul close() compte.
            if not _is_stream_already_stopped(exc):
                failure = exc
        try:
            stream.close(ignore_errors=False)
            self._released_stream_ids.add(id(stream))
        finally:
            # Le registre des propriétaires d'entrée lâche le flux **dans tous
            # les cas**. Total : retirer un flux de sortie, ou un flux jamais
            # inscrit (entrée partagée), est normal et sans effet. Et même une
            # fermeture en échec doit libérer la place : un propriétaire
            # fantôme bloquerait PRESENTATION pour toujours, alors qu'un
            # périphérique réellement encore tenu se signale de lui-même à
            # l'ouverture suivante (`capture_device_busy`).
            release_input_stream(stream)
        if failure is not None:
            raise failure


_PA_STREAM_IS_STOPPED = -9983


def _is_stream_already_stopped(exc: BaseException) -> bool:
    """`PortAudioError(msg, paStreamIsStopped)`, sans importer sounddevice."""
    args = getattr(exc, "args", ())
    return type(exc).__name__ == "PortAudioError" and len(args) > 1 and args[1] == _PA_STREAM_IS_STOPPED


def _tool_status(result: object) -> str | None:
    """Outcome token of a tool result for its Conversation Event; never the result itself."""
    if not isinstance(result, dict):
        return None
    for key in ("status", "disposition"):
        token = safe_error_class(result.get(key))
        if token is not None:
            return token
    ok = result.get("ok")
    return ("ok" if ok else "error") if isinstance(ok, bool) else None


class _UnreadablePresentationTurns:
    """La séance PRESENTATION telle que le bridge la voit quand son lecteur lève (rework Slice 04, F3).

    **Fermée par défaut** : aucune fenêtre n'est vivante, une ouverture est
    refusée sous un code qui n'est pas un refus de fenêtre. La règle P2 tient
    alors avec le seul vocatif — « Jarvis, … » passe, la salle ne passe pas. La
    première version retombait sur le routage SIMPLE, c'est-à-dire qu'un
    lecteur en panne rendait à la salle l'autorité que la séance lui retire.
    """

    code = "presentation_turn_unreadable"

    def window_live(self) -> bool:
        return False

    def open(self, text: object, *, correlation_id: str, spoken_at_s: float | None = None):  # noqa: ANN201
        del text, correlation_id, spoken_at_s
        return _UnreadableOpen(self.code)


class _UnreadableOpen:
    """Refus d'ouverture d'une séance illisible : ni appliqué, ni plan."""

    applied = False
    plan = None

    def __init__(self, code: str) -> None:
        self.code = code


class RealtimeConversationBridge:
    """Relie le flux du fournisseur à Core, à l'agent local et aux projections.

    Propriété du micro : le bridge possède le flux d'entrée pour toute la durée
    de `run()`. Il l'ouvre au début, et il n'existe que deux façons de le fermer.

    - Mode legacy : `_close_input()` — sur envoi manuel, ou quand le VAD serveur
      clôt le tour. Le tour suivant passe par une nouvelle session.
    - Mode continu : jamais en cours de session. Le VAD serveur découpe les
      tours dans un flux ininterrompu, et la fermeture unique a lieu dans le
      `finally` de `run()`, exactement comme aujourd'hui lors d'une annulation.

    C'est délibéré : la séquence d'extinction PortAudio de
    `SoundDeviceRealtimeAudio` est difficile à rendre sûre, et rouvrir le flux à
    chaque tour multiplierait les occasions de la prendre en défaut. Le mode
    continu allonge la durée de vie de la capture sans toucher à sa fermeture.

    Micro ouvert pendant que les haut-parleurs jouent : en mode continu, la
    capture passe par `jarvis.audio.duplex` (annulation d'écho, garde d'écho),
    et les transcripts par `jarvis.runtime.turn_filters` (écho, bruit). Le mode
    legacy reste le repli half-duplex.

    Trois tâches pendant `_consume`, une seule boucle asyncio :

    - le **lecteur** vide le flux du fournisseur sans jamais attendre ;
    - la **lecture** joue l'audio dans l'ordre reçu, et ne remet les
      évènements de fin de sortie (`ORDERED_OUTPUT_EVENTS`) qu'une fois
      l'audio qui les précède réellement joué ;
    - la tâche **principale** traite tout le reste, dès réception.

    C'est ce qui rend le barge-in possible : le fournisseur génère plus vite
    que le temps réel, donc quand l'utilisateur coupe JARVIS, `speech_started`
    arrive alors que des secondes d'audio attendent encore d'être jouées.
    Jouer l'audio dans la boucle principale, comme avant, faisait attendre
    `speech_started` derrière toute la phrase : JARVIS ne s'arrêtait jamais.
    Tous les rappels du runtime (`on_mute` compris) restent appelés par la
    tâche principale — jamais par la lecture, que `mute()` annulerait sous ses
    propres pieds.

    Propriété du travail long : elle a quitté ce bridge en mode continu.

    - Mode legacy : `claude_task` est intercepté, `_call_claude()` attend
      l'agent, et la durée de vie du travail est celle de cette tâche asyncio.
      Annuler le bridge — un `Jarvis Mute` — annule le travail.
    - Mode continu : le transcript complet part vers Core par
      `submit_brain_turn()`, qui rend la main aussitôt. Le travail appartient à
      `BrainOrchestrator`, qui survit à la fermeture de la session vocale
      (Décisions 01 et 11). Ce bridge ne détient plus rien de durable : il
      transporte de l'audio, soumet des tours, et exécute les outils courts de
      Core. La restitution parlée des événements `brain.*` est la tâche 08.
    """

    # Nettement sous le délai d'activité utile le plus court accepté (5 s),
    # pour qu'une tâche longue ne puisse jamais être prise pour un silence.
    CLAUDE_KEEPALIVE_S = 3.0

    def __init__(
        self,
        *,
        core: LocalCoreClient,
        session: RealtimeSession,
        conversation_id: str,
        audio: SoundDeviceRealtimeAudio,
        on_addressed: Callable[[], object],
        on_mute: Callable[[], object],
        on_ambient: Callable[[], object] | None = None,
        on_listening: Callable[[], object] | None = None,
        on_idle: Callable[[], object] | None = None,
        on_thinking: Callable[[], object] | None = None,
        on_speaking: Callable[[], object] | None = None,
        on_response_done: Callable[[], object] | None = None,
        on_brain_pending: Callable[[bool], object] | None = None,
        on_output_event: Callable[[ProtocolEnvelope], object] | None = None,
        on_interruption: Callable[[PlaybackCursor | None], object] | None = None,
        captions: MaestroCaptions | None = None,
        on_turn_abandoned: Callable[[str | None], object] | None = None,
        on_user_speech: Callable[[bool], object] | None = None,
        on_user_voice: Callable[[bool], object] | None = None,
        on_reflex: Callable[..., object] | None = None,
        on_addressed_turn: Callable[..., object] | None = None,
        output_admission: Callable[[str], OutputAdmission | None] | None = None,
        auto_turn: bool = False,
        continuous: bool = False,
        direct_conversation: bool = False,
        on_conversation=None,
        classifier: ConservativeAddressingClassifier | None = None,
        journal: RuntimeJournal | None = None,
        claude=None,
        engagement_window_s: float = 30.0,
        barge_in_confirm_s: float = BARGE_IN_CONFIRM_S,
        barge_in_duck_gain: float = BARGE_IN_DUCK_GAIN,
        barge_in_sustain_s: float = BARGE_IN_SUSTAIN_S,
        barge_in_min_voiced_ms: float = BARGE_IN_MIN_VOICED_MS,
        barge_in_silence_grace_ms: float = BARGE_IN_SILENCE_GRACE_MS,
        barge_in_min_margin_db: float = BARGE_IN_MIN_MARGIN_DB,
        clock: Callable[[], float] | None = None,
        barge_in_authority: BargeInAuthority = BargeInAuthority.ACOUSTIC,
        evidence_store: "VoiceEvidenceStore | None" = None,
        owner_source: "OwnerStateSource | None" = None,
        on_authorization_refused: Callable[[str, str], object] | None = None,
        conversation_events: ConversationEventRecorder | None = None,
        barge_in_decider: str = BARGE_IN_DECIDER_PROVIDER,
        presentation_turns: Callable[[], object] | None = None,
    ) -> None:
        if barge_in_decider not in BARGE_IN_DECIDERS:
            raise ValueError(f"barge_in_decider must be one of {BARGE_IN_DECIDERS}")
        self.barge_in_decider = barge_in_decider
        barge_in_authority = BargeInAuthority(barge_in_authority)
        if barge_in_authority is BargeInAuthority.OWNER and (owner_source is None or not continuous):
            # Jamais d'autorité du propriétaire sans vérificateur pour la
            # porter : JARVIS deviendrait impossible à couper à la voix.
            raise ValueError("owner barge-in authority needs a continuous bridge and an owner-state source")
        self.core = core
        self.session = session
        self.conversation_id = conversation_id
        self.audio = audio
        # Conversation Events (Slice 03b) : spans d'outils et refus de tour,
        # enregistrés sans attente ni exception (`ConversationEventForwarder`).
        self.conversation_events = conversation_events
        self.on_addressed = on_addressed
        self.on_mute = on_mute
        self.on_ambient = on_ambient
        self.on_listening = on_listening
        # Veille de la surface. En continu, la session reste ACTIVE bien
        # au-delà de l'échange qui l'a ouverte : afficher « écoute » pendant
        # ce temps-là fait croire à l'utilisateur que JARVIS se déclenche pour
        # lui à chaque phrase prononcée dans la pièce. Tant que rien ne lui a
        # été adressé (voir `_rest_surface`), l'écran revient à cette veille.
        # Absent : l'ancien comportement, tout retour se fait sur `on_listening`.
        self.on_idle = on_idle
        self.on_thinking = on_thinking
        self.on_speaking = on_speaking
        self.on_response_done = on_response_done
        # Fait indépendant de la parole : « le cerveau doit encore répondre ».
        # Il est publié à part pour que la surface puisse dériver sa couleur
        # au lieu de la recevoir écrasée par le dernier évènement de bouche —
        # sans quoi le préambule du cerveau réflexe, une fois dit, rendrait
        # l'écran à l'écoute alors que le cerveau travaille toujours.
        self.on_brain_pending = on_brain_pending
        # Notifie l'ordonnanceur de parole du cycle de vie des sorties vocales.
        # Le bridge reste le seul lecteur de `session.events()` : ouvrir un
        # second flux ferait que les deux boucles se voleraient les évènements.
        self.on_output_event = on_output_event
        # Prévient l'ordonnanceur que la parole en cours a été coupée, avec ce
        # qui en a réellement été entendu. Il est le seul à savoir quelle
        # `SpeechRequest` la sortie restituait, donc le seul à pouvoir rendre
        # l'historique honnête (critère d'acceptation 2).
        self.on_interruption = on_interruption
        # Sous-titres de Maestro (§ 8 ter) : le texte prononcé suit la file de lecture, derrière son audio.
        self._captions = captions
        self._caption_failed = False
        # Coupé pendant la réflexion : il n'y a pas de phrase à arrêter, mais un
        # tour à abandonner. Sans ce fil, l'interruption ne ferait que taire un
        # cerveau qui continuerait de travailler pour une question périmée.
        self.on_turn_abandoned = on_turn_abandoned
        self.auto_turn = auto_turn
        # Mode continu : la session couvre plusieurs tours, donc le flux
        # d'entrée n'est jamais fermé entre eux. Voir `_consume`.
        self.continuous = continuous
        self.direct_conversation = direct_conversation
        self.on_conversation = on_conversation
        self.classifier = classifier or ConservativeAddressingClassifier()
        self.journal = journal
        # Passerelle vers l'agent Claude local. Absente, l'outil `claude_task`
        # répond une indisponibilité prononçable au lieu d'échouer le tour.
        self.claude = claude
        self._pending_action_id: str | None = None
        self._input_task: asyncio.Task[None] | None = None
        self._input_submitted = False
        self._response_had_audio = False
        # Le cerveau a reçu un tour adressé et n'a pas encore ouvert la bouche.
        # Vrai indépendamment de ce qui joue au haut-parleur : un préambule du
        # cerveau réflexe se dit **pendant** que ce fait reste vrai.
        self._brain_pending = False
        # Une réponse qui a appelé un outil n'est pas la fin du tour : le
        # résultat en déclenche une seconde, qui portera la parole finale.
        self._tool_result_pending = False
        # Lu par le runtime : un outil en cours interdit le délai d'inactivité.
        self.tool_in_flight = False
        # Dernière réponse de Claude tant qu'elle n'a pas été prononcée.
        self._undelivered_answer: str | None = None
        # Le fournisseur annonce le même appel d'outil sur deux évènements
        # (arguments terminés, puis élément terminé) : sans ce garde, Claude
        # travaille deux fois et le résultat est renvoyé deux fois.
        self._dispatched_calls: set[str] = set()
        # Vrai tant qu'une sortie vocale est ouverte. Volontairement indépendant
        # des identifiants fournisseur : une pile qui n'en émet pas
        # (Décision 21) doit quand même se taire quand l'utilisateur parle.
        self._playing = False
        # Identité de cette sortie quand elle en a une : c'est elle qu'on met
        # sur liste noire après l'avoir coupée.
        self._live_output_identity: str | None = None
        # Sorties coupées dont le fournisseur peut encore émettre des blocs :
        # l'annulation fait un aller-retour websocket, et les rejouer
        # remettrait du son après que l'utilisateur a repris la parole. Borné
        # par le nombre de barge-ins, purgé à la fin de chaque réponse.
        self._interrupted_outputs: set[str] = set()
        self._terminal_outputs: deque[str] = deque()
        # Parole coupée par l'utilisateur, transmise une seule fois au prochain
        # tour cerveau faisant autorité (spec §12, étape 6).
        self._interrupted_speech_id: str | None = None
        #: Le dernier tour accepté par Core portait-il son contexte de séance ?
        self._last_submit_context_delivered = False
        # Chronomètre des deux mesures que ce bridge est seul à voir de bout en
        # bout : « l'utilisateur commence à parler → JARVIS émet du son » et
        # « transcript complet → Core a accepté le tour cerveau ». Les deux
        # bornes de chacune sont prises ici, donc sur la même horloge monotone.
        self._latency = LatencyTracker(journal)
        # Segment de parole utilisateur en cours, minté au démarrage du VAD.
        # C'est la clé de jointure de `voice.latency.surface_first_audio`, et il
        # est rappelé sur le tour cerveau pour relier les deux mesures d'un même
        # tour lorsqu'aucune corrélation n'existe encore.
        self._speech_segment_id: str | None = None
        self._speech_segment_started_at: float | None = None
        # Sorties dont le premier bloc audio a déjà été relayé à l'ordonnanceur.
        # Sans ce garde, le relais partirait à chaque bloc — cinquante fois par
        # seconde — alors qu'une seule notification suffit à dater la latence.
        # Purgé à la fin de chaque réponse.
        self._audio_notified_outputs: set[str] = set()
        self._provider_pcm_outputs: set[str] = set()
        self._playback_attempted_outputs: set[str] = set()

        # -- mode continu : tours, écho, barge-in -----------------------------
        # Prévient l'ordonnanceur que l'utilisateur parle (VAD serveur) : il ne
        # lance pas une phrase par-dessus lui.
        self.on_user_speech = on_user_speech
        # Fait d'écran : la voix de l'utilisateur est captée en ce moment
        # (orbe verte). Distinct de `on_user_speech`, qui ne suit que le VAD du
        # fournisseur ou le candidat local : le fil Live n'émet aucun
        # `speech_started`, et l'orbe restait orange ou violette pendant que
        # JARVIS entendait l'utilisateur. Sources : voix soutenue captée
        # localement, transcription partielle de l'entrée, VAD, candidat local.
        self.on_user_voice = on_user_voice
        self._user_voice = False
        self._user_voice_at = 0.0
        self._user_voice_check = False
        # Demande d'accusé de réception à l'ordonnanceur, après un tour adressé.
        self.on_reflex = on_reflex
        # Slice 07 : le tour adressé qui part au cerveau est aussi ce qui
        # décide comment ce tour aura le droit de se manifester en mode
        # présentation. Distinct de `on_reflex`, qui ne concerne que le
        # préambule de surface et s'éteint avec lui.
        self.on_addressed_turn = on_addressed_turn
        # Slice 04 (P2) : le service de tour adressé de la séance PRESENTATION
        # vivante, **relu à chaque transcript** et jamais gardé (une séance naît
        # et meurt sans redémarrer Voice). `None`, ou un lecteur qui rend
        # `None` : aucune séance, et le routage est exactement celui d'avant.
        self.presentation_turns = presentation_turns
        self.output_admission = output_admission
        self._clock = clock or time.monotonic
        self.engagement_window_s = engagement_window_s
        self.barge_in_confirm_s = barge_in_confirm_s
        self.barge_in_duck_gain = barge_in_duck_gain
        self.barge_in_sustain_s = barge_in_sustain_s
        # Preuve locale exigée pendant la fenêtre de confirmation. Voir le bloc
        # de constantes en tête de module pour les variables d'environnement.
        self.barge_in_min_voiced_ms = barge_in_min_voiced_ms
        self.barge_in_silence_grace_s = barge_in_silence_grace_ms / 1000.0
        self.barge_in_min_margin_db = barge_in_min_margin_db
        # Le réveil vaut engagement : la première phrase après F9 est adressée.
        self._last_engaged = self._clock()
        # Dernière voix captée pendant une conversation engagée (`_note_user_voice`).
        self._voice_engaged_at: float | None = None
        # Une voix est captée depuis la dernière transcription finale : la
        # phrase en cours n'est pas encore jugée (`user_voice_holds_session`).
        self._voice_segment_open = False
        # Voix confirmée par la capture locale (signal `user_voice` : au moins
        # 350 ms de trames proches en 0,5 s, au-dessus de l'écho prédit) depuis
        # la dernière transcription finale : première et dernière occurrence.
        # C'est la preuve que le segment en cours vient d'une vraie voix dans
        # la pièce, pas de l'écho de JARVIS ni d'une hallucination sur silence.
        self._segment_local_voice: tuple[float, float] | None = None
        self._closing_segment_local_voice: tuple[float, float] | None = None
        # Voix locale mesurée du segment que le transcript en cours clôt (ms de
        # trames proches), `None` sans capture duplex (pas de mesure).
        self._closing_segment_voice_ms: float | None = None
        self._segment_counters: tuple[int, int] | None = None
        # Bornes du segment en `time.monotonic()` (l'horloge de la mémoire
        # d'entrée de l'audio), pour en extraire le WAV de preuve.
        self._segment_mono: tuple[float, float | None] | None = None
        self._closing_segment_mono: tuple[float, float | None] | None = None
        # Preuve du tour en cours d'envoi, écrite une fois Core l'a accepté.
        self._turn_evidence: dict[str, object] | None = None
        self.evidence_store = evidence_store
        self._echo = EchoGuard(clock=self._clock)
        self._recent_reflexes: deque[str] = deque(maxlen=4)
        self._user_speaking = False
        self._last_playback_end = float("-inf")
        # Segment VAD capté pendant une parole de JARVIS (ou juste après) :
        # seul un tel segment peut être de l'écho. Par élément fournisseur,
        # parce que le transcript arrive après le segment suivant parfois.
        self._segment_near_playback: dict[str, bool] = {}
        self._last_segment_near_playback = False
        # Barge-in en deux temps : la capture locale entend l'utilisateur, la
        # voix de JARVIS baisse ; le VAD du fournisseur confirme, elle se tait.
        self._barge_pending_token = 0
        self._barge_pending = False
        # Le candidat en attente a-t-il baissé la voix ? Toujours en salle
        # ouverte, jamais en Solo Owner (voir `_note_owner_candidate`).
        self._barge_pending_ducked = False
        # Confirmation fournisseur d'un candidat acoustique en cours de preuve :
        # la voix est baissée, la coupure attend que la parole dure
        # `barge_in_sustain_s` (voir `_confirm_sustained_barge_in`).
        self._barge_confirming = False
        # Preuve accumulée pendant cette fenêtre (18/09/2026). `None` quand la
        # capture ne sait pas compter les trames proches : la décision retombe
        # alors sur le seul VAD du fournisseur, comme avant.
        self._barge_voiced_seen = 0          # trames de 10 ms jugées proches
        self._barge_frames_seen = 0          # trames intégrées par la capture
        self._barge_counters: tuple[int, int] | None = None   # derniers compteurs lus
        self._barge_peak_margin_db = 0.0     # plus fort dépassement observé
        self._barge_ducked_at = 0.0          # instant de la baisse (boucle)
        self._barge_voice_at = 0.0           # dernière trame proche observée
        # Candidat acoustique refermé faute de confirmation : quand (horloge de
        # la boucle), et combien d'affilée sur la parole en cours de JARVIS.
        # Voir `_on_barge_timeout` et `_late_barge_confirmation`.
        self._barge_rejected_at: float | None = None
        self._barge_rejections = 0
        # -- Confirmation par la transcription (fil GPT-Live, 12/12/2026) ------
        # Le fil Live n'émet jamais `speech_started` : le seul signe que le
        # fournisseur a entendu des mots est la transcription de l'entrée. Elle
        # confirme le candidat acoustique ouvert à `_barge_candidate_at`, si ce
        # qu'elle dit n'est pas ce que JARVIS vient lui-même de prononcer.
        self._barge_candidate_at: float | None = None
        self._barge_user_text = ""
        self._recent_assistant_text = ""
        # -- La main tenue par le cerveau, sans un mot (19/09/2026) -----------
        # Corrélation du tour confié au cerveau qui n'a pas encore ouvert la
        # bouche, et l'instant où il est parti. Tant qu'elle vaut quelque chose,
        # JARVIS tient la main : le barge-in est armé comme pendant la parole,
        # et ce qu'il coupe alors n'est pas une phrase, c'est ce tour-là.
        self._brain_floor_correlation: str | None = None
        self._brain_floor_at = 0.0
        # -- Solo Owner : autorité du propriétaire (voir `BargeInAuthority`) --
        self.barge_in_authority = barge_in_authority
        self._owner_source = owner_source if barge_in_authority is BargeInAuthority.OWNER else None
        # Boucle qui reçoit les états du fil du vérificateur, posée par
        # `_consume` le temps de l'abonnement.
        self._owner_loop: asyncio.AbstractEventLoop | None = None
        self._owner_attached = False
        # Dernier état de l'autorité effective, pour ne tracer que ses changements.
        self._owner_ready: bool | None = None
        # Dernier état du propriétaire accepté : un état qui n'est pas plus
        # récent (séquence) ou qui vient d'une session antérieure est écarté.
        self._owner_session = 0
        self._owner_sequence = 0
        # Corrélation avec le VAD du fournisseur (diagnostic seulement) : son
        # dernier `speech_started` pendant que JARVIS parlait sans propriétaire
        # confirmé, et la dernière coupure du propriétaire pas encore corrélée.
        self._provider_speech_at: float | None = None
        self._owner_stopped_at: float | None = None
        # Tâche 06 : la capture a-t-elle accepté de confier sa garde au
        # propriétaire (tampon de rejeu présent) ? Sans cela, la garde reste
        # acoustique, comme en tâche 05.
        self._owner_gated = False
        # Dernière ouverture du flux demandée, pour dater son rejeu, et
        # instant de capture du dernier arrêt local du propriétaire.
        self._owner_replay_context: dict[str, object] | None = None
        self._owner_stop_stream_ms: int | None = None
        self._last_replay_ms: int | None = None
        # -- Solo Owner : entrée filtrée par l'identité (tâche 07) ------------
        # Le runtime est prévenu quand Solo Owner se referme en cours de
        # session (alerte visible, état lu par le Control Center).
        self.on_authorization_refused = on_authorization_refused
        # Flux du propriétaire ouvert vers le fournisseur, et dernier instant
        # (horloge du bridge) où il l'était : un segment du VAD fournisseur
        # n'est attribué au propriétaire que s'il commence pendant, ou peu
        # après — le fournisseur segmente le rejeu avec un temps de retard.
        self._owner_flow_open = False
        self._owner_forwarded_at: float | None = None
        self._segment_owner: dict[str, bool] = {}
        self._last_segment_owner = False
        # L'ordonnanceur est-il tenu par un candidat local (voix pas encore
        # jugée, ou propriétaire reconnu) ? Voir `_hold_for_candidate`.
        self._local_speech = False
        # Dernier état remis à l'ordonnanceur (VAD fournisseur ou candidat local).
        self._notified_speech = False
        # Solo Owner refermé faute de vérificateur : une seule fois par session.
        self._owner_lost = False
        # Traces d'entrée écartée côté fournisseur, bornées par minute.
        self._drop_traces: deque[float] = deque()
        self._drops_suppressed = 0
        # Plomberie de `_consume` (voir la docstring de la classe).
        self._inbox: asyncio.Queue | None = None
        self._playout: asyncio.Queue | None = None
        self._seq = 0
        self._queued_audio = 0
        self._device_fence_pending = 0
        self._live_output_quiescent = True
        # Byte generation, separate from provider output identity: Live may
        # append more PCM to the same output while a native drain is pending.
        self._live_output_generation = 0
        self._live_drain_reconcile: asyncio.Task | None = None
        # Live end of speech (Slice 02): True once audio resumed since the last
        # relayed quiescence, so `LIVE_OUTPUT_AUDIBLE` goes out once per burst,
        # not fifty times a second.
        self._live_audible_relayed = False
        self._drop_audio_before = 0
        self._unfinished = 0
        self._idle = asyncio.Event()
        self._idle.set()
        # Sorties reçues du fournisseur et pas encore finies de jouer ici, par
        # identité (voir `_output_identity`). Tenues par le lecteur, retirées
        # quand la fin de la sortie est traitée.
        self._received_outputs: dict[str, dict[str, object]] = {}
        self._last_correlation_id: str | None = None
        # Dernier envoi d'une annulation ou d'une troncature (barge-in).
        self._control_sent_at = float("-inf")

    async def _call(self, callback: Callable[[], object] | None) -> None:
        if callback is None:
            return
        value = callback()
        if hasattr(value, "__await__"):
            await value

    async def _note_brain_pending(self, pending: bool) -> None:
        """Publier le fait « le cerveau doit encore répondre », à sa transition.

        Deux faits vivent côte à côte pendant un tour : le cerveau réfléchit,
        et quelque chose est en train d'être dit. Les mélanger dans un seul
        état laissait la fin d'un préambule décider de l'écran à la place du
        cerveau ; ici chacun est publié pour lui-même, et la surface dérive la
        couleur qu'elle affiche.
        """

        if self._brain_pending == pending:
            return
        self._brain_pending = pending
        await self._call_with(self.on_brain_pending, pending)

    async def _call_with(self, callback: Callable[[object], object] | None, argument: object) -> None:
        """Comme `_call`, pour un rappel qui reçoit une valeur."""

        if callback is None:
            return
        value = callback(argument)
        if hasattr(value, "__await__"):
            await value

    @staticmethod
    def _output_identity(payload: dict[str, object]) -> str | None:
        """Nommer la sortie d'un évènement comme le fait `PlaybackCursor`.

        Même règle que `SoundDeviceRealtimeAudio.playback_cursor()` : la
        demande de parole d'abord, l'identifiant local de sortie ensuite pour un
        réflexe de surface qui n'en a pas. Les deux doivent coïncider, sinon le
        curseur d'un barge-in désignerait une sortie que le bridge ne
        reconnaîtrait pas.
        """

        return _optional_text(payload.get("speech_id")) or _optional_text(payload.get("output_id"))

    def _track_playback_output(self, event: ProtocolEnvelope) -> None:
        """Rattacher la comptabilité de lecture à la sortie de cet évènement.

        Appelé à l'ouverture de la sortie *et* sur chaque bloc audio : c'est le
        seul moyen de récupérer `item_id`, qui n'existe qu'après l'ouverture, et
        de recaler la comptabilité si l'ouverture a été manquée. Un évènement
        sans identifiant de sortie ne déclare rien.
        """

        payload = event.payload
        identity = self._output_identity(payload)
        self._playing = True
        if identity:
            self._live_output_identity = identity
        self.audio.set_active_output(
            speech_id=_optional_text(payload.get("speech_id")),
            output_id=_optional_text(payload.get("output_id")),
            response_id=_optional_text(payload.get("response_id")),
            item_id=_optional_text(payload.get("item_id")),
            content_index=payload.get("content_index"),
            output_index=payload.get("output_index"),
        )

    def _output_was_interrupted(self, payload: dict[str, object]) -> bool:
        """Vrai si cet évènement appartient à une sortie déjà coupée."""

        if getattr(self.session, "playback_suppressed", False):
            return True  # Live cannot identify a safe new output after interruption.
        identity = self._output_identity(payload)
        return identity is not None and identity in self._interrupted_outputs

    def _release_playback_output(self, event: ProtocolEnvelope) -> None:
        """Constater la fin d'une sortie : plus rien ne joue, plus rien à couper."""

        identity = self._output_identity(event.payload)
        self._playing = False
        if identity is None or identity == self._live_output_identity:
            self._live_output_identity = None
        if identity is not None:
            if identity not in self._terminal_outputs:
                self._terminal_outputs.append(identity)
            self._interrupted_outputs.add(identity)
            while len(self._terminal_outputs) > 128:
                self._interrupted_outputs.discard(self._terminal_outputs.popleft())
            self._received_outputs.pop(identity, None)
        output_id = _optional_text((event.payload or {}).get("output_id"))
        if output_id is not None:
            self._audio_notified_outputs.discard(output_id)
            self._provider_pcm_outputs.discard(output_id)
            self._playback_attempted_outputs.discard(output_id)

    async def _barge_in(self, *, owner: OwnerStateSnapshot | None = None, reason: str = "user_speech") -> None:
        """Interrompre JARVIS parce que l'utilisateur parle (spec §12, mode continu).

        `reason` : `user_speech` (la voix de la personne, tous les déclencheurs d'avant) ou `event_interrupt` (la
        personne vient de régler à l'écran ce dont Maestro parlait, Slice 13 agent-delegation-module-v1 :
        `interrupt_for_event`). Une seule séquence d'arrêt pour les deux ; la raison n'entre que dans la trace.

        Invalider la sortie avant toute attente native, puis demander l'arrêt
        local sans dépendre du fournisseur. Une deadline native rend pending,
        jamais une fausse confirmation d'arrêt. Annulation et troncature suivent
        avec le curseur conservateur de la partie effectivement en lecture.

        Rien n'est annulé côté travail : couper la parole n'est pas annuler la
        tâche (Décisions 15 et 35). Le tour utilisateur qui suit portera
        simplement `interrupted_speech_id`, et c'est le cerveau qui décidera.

        C'est le mécanisme d'arrêt ; ce qui le déclenche relève de la
        politique (`BargeInAuthority`). `owner` : l'état du propriétaire qui a
        autorisé la coupure en Solo Owner, pour dater l'arrêt sur l'horloge de
        la capture ; absent, rien ne change à la trace d'avant.

        Interruption unifiée (Slice 05) : sur les deux chemins, la bouche est
        prévenue d'abord que l'utilisateur prend la parole (`FLOOR_TAKEN`,
        `SpeechScheduler.note_floor_taken`) — avant l'arrêt du périphérique,
        sans point de suspension — pour que rien d'ancien ne démarre pendant
        les attentes qui suivent. La décision d'adressage qui lève ce gel
        vient ensuite du classement du transcript (`_decide_floor`) ou de Core.
        """

        started = time.perf_counter()
        # Rien ne jouait et le cerveau tenait la main : ce que l'utilisateur
        # reprend n'est pas une phrase, c'est le tour en cours de réflexion.
        thinking_floor = not self._output_live() and self._brain_floor()
        suppress = getattr(self.session, "suppress_playback_until_session_end", None)
        if callable(suppress) and not thinking_floor:
            # Rien ne jouait : aucune queue à couper, donc rien à verrouiller (verrouiller ici rendait muette la
            # réponse du cerveau qui suivait).
            suppress()  # Fence both queued and future PCM before any device await.
        # C'est un `await`, mais le gestionnaire de la bouche
        # (`SpeechScheduler.note_output_event`, câblé directement par
        # `voice_v2.py`) ne se suspend jamais sur ce message : il revient avant
        # l'arrêt du périphérique, gel posé. Une panne de la bouche ne doit
        # jamais empêcher cet arrêt : Jarvis parlerait par-dessus l'utilisateur.
        try:
            await self._notify_output(ProtocolEnvelope(message_type=FLOOR_TAKEN, payload={
                "while": "thinking" if thinking_floor else "speaking",
                "correlation_id": self._brain_floor_correlation if thinking_floor else None,
            }))
        except Exception as exc:  # noqa: BLE001 - l'arrêt local passe avant tout ; la panne est tracée
            self._trace(
                "voice.floor_taken_failed",
                f"La bouche n'a pas pu geler la file : {type(exc).__name__}: {exc}",
                level="error",
                data={"conversation_id": self.conversation_id,
                      "session_id": str(getattr(self.session, "session_id", "")) or None,
                      "code": "floor_taken_failed", "exception_type": type(exc).__name__,
                      "while": "thinking" if thinking_floor else "speaking"},
            )
        # Tout l'audio déjà reçu et pas encore joué appartient à ce qui vient
        # d'être coupé : la tâche de lecture le jettera au lieu de le jouer.
        self._drop_audio_before = self._seq
        # Le sous-titre de ce qui vient d'être coupé disparaît avec la voix.
        self._clear_captions(cut=True)
        self._barge_pending = False
        self._barge_confirming = False
        self._barge_counters = None
        self._barge_pending_token += 1
        self._barge_rejected_at = None
        self._barge_rejections = 0
        self._barge_candidate_at = None
        self._barge_user_text = ""
        self._last_engaged = self._clock()
        if self._live_output_identity in self._received_outputs:
            self._canonical_playback(self._received_outputs[self._live_output_identity], terminal=True)
        interrupted = self._live_output_identity
        targets = set(self._received_outputs)
        if interrupted is not None:
            targets.add(interrupted)
        self._interrupted_outputs.update(targets)
        stopped = await self.audio.stop_output()
        if self._barge_pending_ducked:
            # Voix baissée pendant la confirmation : la sortie est coupée, la
            # prochaine réponse repart à plein volume.
            self._set_output_gain(1.0)
            self._barge_pending_ducked = False
        stop_stream_ms = self._capture_stream_ms() if owner is not None and stopped is not False else None
        if owner is not None:
            self._owner_stop_stream_ms = stop_stream_ms
        # Le curseur de l'audio décrit la dernière sortie *jouée*. Si plus rien
        # ne jouait (la sortie coupée n'avait encore rien fait entendre), il
        # désignerait une phrase déjà entendue en entier : pas de curseur.
        cursor = self.audio.playback_cursor() if interrupted is not None else None
        stop_latency_ms = round((time.perf_counter() - started) * 1000, 1)
        # Toute sortie reçue et pas finie est coupée, pas seulement celle qui
        # jouait : une sortie dont aucun bloc n'est encore sorti enverrait
        # sinon la suite de sa phrase après la parole de l'utilisateur.
        targets = set(self._received_outputs)
        if interrupted is not None:
            targets.add(interrupted)
        self._interrupted_outputs.update(targets)
        for identity, entry in self._received_outputs.items():
            heard = 0.0
            if cursor is not None and identity == interrupted and float(entry.get("audio_ms") or 0) > 0:
                heard = min(1.0, cursor.played_ms / float(entry["audio_ms"]))
            # L'écho possible ne porte que sur ce qui a été entendu.
            self._echo.limit(identity, heard)
        self._playing = False
        self._live_output_identity = None
        if cursor is not None:
            self._interrupted_speech_id = cursor.speech_id
        else:
            newest = next(reversed(self._received_outputs.values()), None)
            self._interrupted_speech_id = (
                _optional_text(newest.get("speech_id")) or _optional_text(newest.get("output_id")) if newest else None
            )
        if thinking_floor:
            # Aucune phrase n'a été entendue, donc aucune n'a été coupée.
            # Laisser une marque ici ferait dire au tour suivant que
            # l'utilisateur a interrompu JARVIS en train de parler.
            self._interrupted_speech_id = None
        await self._call_with(self.on_interruption, cursor)
        data: dict[str, object] = {
            "conversation_id": self.conversation_id,
            "session_id": str(getattr(self.session, "session_id", "")) or None,
            "speech_id": cursor.speech_id if cursor is not None else None,
            "played_ms": cursor.played_ms if cursor is not None else None,
            "provider_item_id": cursor.provider_item_id if cursor is not None else None,
            "output_id": interrupted,
            "stop_latency_ms": stop_latency_ms,
            # Mesure 4 des six de `04-testing-and-quality.md`. Elle est née
            # avec la tranche 09c et n'a pas besoin d'un second évènement :
            # seul son nom manquait pour qu'elle se trouve comme les cinq
            # autres. `speech_id` est sa clé de jointure.
            "measure": LATENCY_LOCAL_OUTPUT_STOPPED if stopped is not False else "local_output_stop_requested",
            "elapsed_ms": stop_latency_ms,
            "device_stopped": stopped is not False,
            "cleanup_pending": stopped is False,
        }
        if owner is not None:
            data["trigger"] = BargeInAuthority.OWNER.value
        data["reason"] = reason
        self._trace("voice.barge_in", "Interruption demandée, nettoyage audio en attente" if stopped is False
                    else "Un évènement de l'écran a coupé la parole de Maestro" if reason == "event_interrupt"
                    else "L'utilisateur a coupé la parole de JARVIS", data=data)
        if owner is not None and stopped is not False:
            self._trace_owner_stop(owner, stop_stream_ms=stop_stream_ms, data=data)
        if thinking_floor:
            # Le fournisseur ne génère rien : `response.cancel` n'aurait rien à
            # annuler, et il n'y a pas d'historique à tronquer. Ce qui doit
            # s'arrêter est ailleurs — dans Core, où le tour réfléchit encore.
            await self._abandon_brain_turn()
            return
        await self._cancel_provider_output(cursor)
        if getattr(self.session, "requires_local_quiescence_without_output_final", False):
            await self._rest_after_live_interruption(device_stopped=stopped is not False)

    #: Borne de l'attente de `interrupt_for_event` : la tâche principale peut être prise par un autre évènement.
    EVENT_INTERRUPT_WAIT_S = 2.0

    async def interrupt_for_event(self, reason: str = "event_interrupt") -> bool:
        """Couper Maestro parce que la personne vient de régler à l'écran ce dont il parlait (Slice 13).

        Le seul point d'entrée de l'extérieur du bridge (l'ordonnanceur de parole) vers la séquence du barge-in : il
        dépose la demande dans la boîte de la tâche principale, qui exécute `_barge_in(reason=…)` comme pour une voix,
        sans second chemin d'arrêt. Rend True si une parole a été coupée, False s'il n'y avait rien à couper, si le
        bridge ne tourne pas ou si la tâche principale n'a pas répondu à temps (tracé).
        """

        inbox = self._inbox
        if inbox is None:
            return False
        done, box = asyncio.Event(), {"reason": reason, "cut": False}
        self._begin_item()
        inbox.put_nowait(("event_interrupt", box, done))
        try:
            await asyncio.wait_for(done.wait(), timeout=self.EVENT_INTERRUPT_WAIT_S)
        except TimeoutError:
            self._trace("voice.event_interrupt.timeout", "Coupure pour un évènement de l'écran non confirmée à temps",
                        level="warning", data={"conversation_id": self.conversation_id, "reason": reason,
                                               "code": "event_interrupt_timeout"})
            return False
        return bool(box["cut"])

    async def _on_event_interrupt(self, reason: str) -> bool:
        """Sur la tâche principale : la séquence du barge-in si Maestro parle, rien sinon (jamais sur la réflexion).

        La réflexion du cerveau n'est pas coupée : un évènement de l'écran n'est pas une prise de parole, le tour en
        cours reste dû (contrairement à `_abandon_brain_turn`).
        """

        if not self._interruptible_output():
            self._trace("voice.event_interrupt.nothing_to_cut", "Évènement de l'écran : Maestro ne parlait pas",
                        data={"conversation_id": self.conversation_id, "reason": reason})
            return False
        await self._barge_in(reason=reason)
        return True

    async def _rest_after_live_interruption(self, *, device_stopped: bool) -> None:
        """Rendre l'écran après un barge-in sur le fil Live.

        Sur le fil classique, la réponse annulée revient en `response.done`,
        qui rend l'écoute. GPT-Live n'émet aucune fin de sortie, et la seule
        fin de parole qu'il reste — la quiescence constatée après un bloc
        joué — n'arrive plus : l'audio de la sortie coupée est jeté avant
        lecture. Sans ce retour, l'orbe restait orange pour le reste de la
        session (trace du 14/10, 19:34:40), y compris pendant que le cerveau
        travaillait, et repassait à l'orange à chaque silence de l'utilisateur.
        """

        if device_stopped:
            # Le périphérique est arrêté : plus rien ne joue ici. Une sortie
            # suivante rouvre la lecture (`_live_output_quiescent = False`).
            self._live_output_quiescent = True
            self._received_outputs.clear()
            self._live_audible_relayed = False
        try:
            await self._rest_surface()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._trace(
                "voice.live.surface_rest_failed",
                "Retour de surface impossible après une interruption",
                level="warning",
                data={"conversation_id": self.conversation_id,
                      "code": "live_surface_rest_failed",
                      "exception_type": type(exc).__name__},
            )

    async def _abandon_brain_turn(self) -> None:
        """Rendre la main quand l'utilisateur coupe un cerveau silencieux.

        Trois effets, et pas un de plus :

        - la main est rendue (`_release_brain_floor`), donc le barge-in se
          désarme de lui-même jusqu'au prochain tour ;
        - le tour est abandonné en aval (`on_turn_abandoned`) : l'ordonnanceur
          retire sa parole de la file et prie Core d'arrêter la tâche. Sans ce
          fil, l'interruption ne ferait que **taire** le cerveau, qui
          continuerait de réfléchir et répondrait plus tard, en travers ;
        - l'écran repasse à l'écoute, parce que c'est exactement ce qui se
          passe : plus personne ne parle, plus personne ne réfléchit, et
          l'utilisateur a la parole.

        Ce que le tour avait lancé — jobs, sous-agents — continue : couper la
        parole n'annule pas la tâche (Décisions 15 et 35), et Core ne touche
        pas aux exécutions en cours (`BrainOrchestrator.cancel_turn`).
        """

        correlation_id = self._release_brain_floor()
        self._trace(
            "voice.brain_turn_abandoned",
            "L'utilisateur a repris la parole pendant la réflexion : le tour est abandonné",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "correlation_id": correlation_id,
                  # La promesse, rendue vérifiable dans la trace.
                  "work_cancelled": False},
        )
        await self._call_with(self.on_turn_abandoned, correlation_id)
        # Le cerveau ne doit plus rien : sans ce fait, la surface continuerait
        # d'afficher le violet de la réflexion par-dessus l'écoute retrouvée.
        await self._note_brain_pending(False)
        await self._call(self.on_listening)

    def _capture_stream_ms(self) -> int | None:
        """Instant présent sur l'horloge de la capture duplex, s'il y en a une."""

        value = getattr(getattr(self.audio, "capture", None), "stream_ms", None)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _trace_owner_stop(self, owner: OwnerStateSnapshot, *, stop_stream_ms: int | None, data: dict[str, object]) -> None:
        """Dater une coupure du propriétaire : début de parole → confirmation → arrêt local.

        Tout sur l'horloge de la capture (millisecondes d'audio capté depuis le
        début de la session), la même que celle de l'état du propriétaire :
        les écarts ne dépendent ni du retard du fil du vérificateur ni de celui
        de la boucle. `stop_latency_ms`, lui, mesure l'appel d'arrêt local.
        Le fournisseur n'y figure qu'en corrélation : avait-il déjà signalé la
        parole, et depuis combien de temps.
        """

        now = self._clock()
        lead, self._provider_speech_at = self._provider_speech_at, None
        self._owner_stopped_at = now
        if lead is not None and now - lead > self.OWNER_ADVISORY_WINDOW_S:
            lead = None
        onset, confirmed = owner.owner_onset_ms, owner.confirmed_ms

        def gap(start: int | None, end: int | None) -> int | None:
            # Horloges incohérentes (session changée entre-temps) : pas de chiffre.
            return end - start if start is not None and end is not None and end >= start else None

        self._trace(
            BARGE_IN_OWNER_CONFIRMED_KIND,
            "Propriétaire reconnu pendant que JARVIS parlait : sortie coupée localement",
            data={
                "conversation_id": self.conversation_id,
                "session": owner.session,
                "sequence": owner.sequence,
                "candidate_onset_ms": owner.candidate_onset_ms,
                "owner_onset_ms": onset,
                "confirmed_ms": confirmed,
                "stop_stream_ms": stop_stream_ms,
                "confirm_ms": gap(onset, confirmed),
                "confirm_to_stop_ms": gap(confirmed, stop_stream_ms),
                "onset_to_stop_ms": gap(onset, stop_stream_ms),
                "stop_latency_ms": data.get("stop_latency_ms"),
                "owner_score": owner.owner_score,
                "evidence_ms": owner.evidence_ms,
                "speech_id": data.get("speech_id"),
                "output_id": data.get("output_id"),
                "played_ms": data.get("played_ms"),
                "provider_speech_started": lead is not None,
                "provider_lead_ms": round((now - lead) * 1000) if lead is not None else None,
            },
        )

    async def _cancel_provider_output(self, cursor: PlaybackCursor | None) -> None:
        """Annuler la génération, puis aligner l'historique du fournisseur.

        Aucune des deux étapes n'est vitale pour que le son s'arrête — c'est
        déjà fait. Un échec dégrade donc le tour (le modèle croira avoir dit
        plus que ce qui a été entendu) sans jamais casser la session vocale.

        Sans curseur, il n'y a rien à tronquer : une pile qui n'émet pas
        d'identifiant de sortie (Gemini Live, Décision 21) traverse ce chemin
        sans exception.
        """

        # Les réponses du fournisseur à ces deux commandes arrivent plus tard
        # dans le flux : une erreur qui les suit de près est la leur.
        self._control_sent_at = self._clock()
        if not supports_output_control(self.session):
            self._trace(
                "voice.barge_in_degraded",
                "La pile vocale active ne sait pas annuler sa sortie : le fournisseur continue de générer",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "barge_in_without_output_control"},
            )
            return
        try:
            await self.session.cancel_output(cursor)
        except Exception as exc:
            self._trace(
                "voice.barge_in_degraded",
                f"Annulation de la sortie refusée par le fournisseur: {type(exc).__name__}: {exc}",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "barge_in_cancel_failed"},
            )
        if cursor is None:
            self._trace(
                "voice.barge_in_degraded",
                "Aucun curseur de lecture : l'historique du fournisseur n'est pas tronqué",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "barge_in_without_cursor"},
            )
            return
        try:
            await self.session.truncate(cursor)
        except Exception as exc:
            # `truncate()` lève quand aucun élément fournisseur ne correspond :
            # c'est une troncature impossible, pas une panne de la voix.
            self._trace(
                "voice.barge_in_degraded",
                f"Troncature de l'historique fournisseur impossible: {type(exc).__name__}: {exc}",
                level="warning",
                data={
                    "conversation_id": self.conversation_id,
                    "speech_id": cursor.speech_id,
                    "played_ms": cursor.played_ms,
                    "code": "barge_in_truncate_failed",
                },
            )

    def _open_speech_segment(self) -> str:
        """Ouvrir un segment de parole utilisateur et démarrer son chronomètre.

        Le segment est l'unique chose qui existe à cet instant : le fournisseur
        n'a encore ni transcrit ni corrélé quoi que ce soit. Son identifiant est
        donc la clé de jointure de la mesure 1, et il est rappelé sur la mesure 2
        pour que les deux se lisent comme un seul tour.
        """

        segment_id = new_id()
        self._speech_segment_id = segment_id
        self._speech_segment_started_at = self._clock()
        self._latency.mark(LATENCY_SURFACE_FIRST_AUDIO, segment_id)
        return segment_id

    async def _note_first_audio(self, event: ProtocolEnvelope) -> None:
        """Dater le premier son rendu, et n'en prévenir l'ordonnanceur qu'une fois.

        Deux choses distinctes se jouent sur le premier bloc audio d'une sortie.

        1. Mesure 1 : le temps écoulé depuis que l'utilisateur a commencé à
           parler. Elle est fermée quel que soit l'auteur du son — un réflexe de
           surface comme une parole du cerveau —, parce que ce que la mesure
           décrit est le silence qu'a subi l'utilisateur, pas sa provenance.
           `source` dit laquelle des deux a rendu la main.
        2. Mesure 3 : elle appartient à l'ordonnanceur de parole, seul à savoir
           quand la demande du cerveau lui est parvenue. Le bridge est en
           revanche le seul lecteur du flux fournisseur (voir `on_output_event`)
           donc le seul à voir l'audio : il relaie, une fois par sortie.
        """

        payload = event.payload or {}
        speech_id = _optional_text(payload.get("speech_id"))
        output_id = _optional_text(payload.get("output_id"))
        # Le segment n'est pas refermé ici : c'est la marque qui est consommée,
        # donc un second bloc audio ne réémet rien, et l'identifiant reste
        # disponible pour relier le tour cerveau à la mesure 1.
        segment_id = self._speech_segment_id
        first_output_write = output_id is not None and output_id not in self._audio_notified_outputs
        if segment_id is not None and first_output_write:
            common = {
                "conversation_id": self.conversation_id,
                "session_id": str(getattr(self.session, "session_id", "")) or None,
                "segment_id": segment_id,
                "speech_id": speech_id,
                "output_id": output_id,
                "source": SpeechProvenance.BRAIN.value if speech_id else SpeechProvenance.SURFACE_REFLEX.value,
            }
            started = self._speech_segment_started_at
            output_elapsed = None if started is None else round(max(0.0, self._clock() - started) * 1000, 1)
            if output_elapsed is not None:
                self._trace(
                    "voice.latency.output_first_write",
                    f"Output first successful audio write: {output_elapsed} ms",
                    data={**common, "elapsed_ms": output_elapsed,
                          "delivery_boundary": "successful_native_write"},
                )
            elapsed = self._latency.measure(
                LATENCY_SURFACE_FIRST_AUDIO,
                segment_id,
                kind=LATENCY_SURFACE_FIRST_AUDIO_KIND,
                data=common,
            )
            if elapsed is not None:
                self._trace(
                    LATENCY_FIRST_AUDIBLE_REACTION_KIND,
                    f"First successful audio write: {elapsed} ms",
                    data={**common, "elapsed_ms": elapsed,
                          "delivery_boundary": "successful_native_write"},
                )
        if first_output_write:
            self._audio_notified_outputs.add(output_id)
            await self._notify_output(event)
        if ((first_output_write or not self._live_audible_relayed)
                and getattr(self.session, "requires_local_quiescence_without_output_final", False)):
            # Live end of speech: the scheduler attributes this audio to the
            # speech it dispatched, and restarts its quiescence grace. Once per
            # burst (after each quiescence) and once per provider output, so a
            # device that never proves a drain still reports new speech.
            self._live_audible_relayed = True
            await self._notify_output(ProtocolEnvelope(
                message_type=LIVE_OUTPUT_AUDIBLE,
                payload={"output_id": output_id, "speech_id": speech_id},
            ))

    async def _decide_floor(self, decision: str) -> None:
        """Dire à la bouche ce que le segment classé s'est révélé être (Slice 05).

        Envoyé pour chaque segment classé, coupure ou non : la bouche ignore
        une décision quand elle ne tient aucun gel (`note_floor_decided`).
        `decision` ∈ `FLOOR_DECISIONS` (`jarvis/domain/voice_playback.py`).
        """

        try:
            await self._notify_output(ProtocolEnvelope(message_type=FLOOR_DECIDED, payload={
                "decision": decision,
                # Seul un tour parti vers Core a une corrélation à lui.
                "correlation_id": self._last_correlation_id if decision in ("addressed", "uncertain") else None,
            }))
        except Exception as exc:  # noqa: BLE001 - le tour de l'utilisateur continue ; le gel tombera au filet
            self._trace(
                "voice.floor_decided_failed",
                f"La bouche n'a pas reçu la décision d'adressage : {type(exc).__name__}: {exc}",
                level="error",
                data={"conversation_id": self.conversation_id, "code": "floor_decided_failed",
                      "exception_type": type(exc).__name__, "decision": decision},
            )

    async def _notify_output(self, event: ProtocolEnvelope) -> None:
        """Relayer un évènement de sortie vocale à l'ordonnanceur de parole."""

        if self.on_output_event is None:
            return
        value = self.on_output_event(event)
        if hasattr(value, "__await__"):
            await value

    def _trace(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        if self.journal is not None:
            self.journal.emit(kind, message, level=level, data=data)

    # -- Conversation Events (Slice 03b) ---------------------------------------

    def _tool_event(self, event_type: ConversationEventType, call_id: str, name: str, *, at,
                    started_at=None, started: float | None = None, status: object = None,
                    error_class: str | None = None, journal_kind: str | None = "") -> dict[str, object]:
        """Record a tool span edge; journal `data` entry joining it. Never arguments nor results.

        Tool journal lines carry only `{call_id, arguments|result}`: the event joins
        them by `conversation_event_id` only (no join keys, contract rule).
        """

        recorder = self.conversation_events
        span_id = optional_id(call_id)
        if recorder is None or span_id is None:
            return {}  # no call id: no stable identity, nothing recorded
        try:
            kind = ("tool.call" if event_type is ConversationEventType.TOOL_CALL_STARTED else "tool.result") \
                if journal_kind == "" else journal_kind
            attributes: dict[str, object] = {"tool_name": safe_error_class(name) or "unknown", "arguments_redacted": True}
            for key, value in (("status", status), ("error_class", error_class)):
                token = safe_error_class(value)
                if token is not None:
                    attributes[key] = token
            fields: dict[str, object] = {"span_id": span_id, "attributes": attributes,
                                         "session_id": optional_id(str(getattr(self.session, "session_id", "")) or None),
                                         "trace_ref": journal_trace(kind) if kind else None}
            if started_at is not None:
                fields["started_at"] = started_at
                if started is not None:
                    attributes["duration_ms"] = max(0, round((time.monotonic() - started) * 1000))
            event_id = recorder.record(event_type, producer=PRODUCER_REALTIME_AUDIO,
                                       conversation_id=self.conversation_id, source_ids=(span_id,),
                                       occurred_at=at, **fields)
            return journal_ref(event_id)
        except Exception as exc:  # noqa: BLE001 - instrumentation never changes the tool call
            self._note_producer_failure(event_type, exc)
            return {}

    def _turn_rejected_event(self, correlation_id: str, *, code: object, error_class: str,
                             status: int | None = None) -> dict[str, object]:
        """`system.failure` for a user turn Core did not take (never the text, never the raw error)."""

        recorder = self.conversation_events
        correlation = optional_id(correlation_id)
        if recorder is None or correlation is None:
            return {}
        try:
            code_token = safe_error_class(code) or "brain_turn_rejected"
            attributes: dict[str, object] = {"code": code_token, "reason": "brain_turn_rejected"}
            if safe_error_class(error_class) is not None:
                attributes["error_class"] = error_class
            if isinstance(status, int) and not isinstance(status, bool):
                attributes["status"] = status
            event_id = recorder.record(
                ConversationEventType.SYSTEM_FAILURE, producer=PRODUCER_REALTIME_AUDIO,
                conversation_id=self.conversation_id, source_ids=(correlation, "brain_turn_rejected"),
                occurred_at=utc_now(), correlation_id=correlation,
                session_id=optional_id(str(getattr(self.session, "session_id", "")) or None),
                trace_ref=journal_trace("voice.brain_turn_rejected"), attributes=attributes)
            return journal_ref(event_id)
        except Exception as exc:  # noqa: BLE001 - instrumentation never changes turn submission
            self._note_producer_failure(ConversationEventType.SYSTEM_FAILURE, exc)
            return {}

    def _note_producer_failure(self, event_type: ConversationEventType, exc: Exception) -> None:
        """Journal a recording bug. Called from `except` branches, including the one that
        re-raises a failing tool call: a journal failure here must not replace that error."""
        try:
            self._trace("voice.conversation_events.producer_failed", "Conversation event not recorded",
                        level="warning", data={"conversation_id": self.conversation_id,
                                               "event_type": event_type.value, "exception_type": type(exc).__name__})
        except Exception:  # noqa: BLE001
            # intentional: double fault (recorder and journal both failing); the original
            # tool or turn error, which the caller re-raises or reports, is what matters.
            pass

    def _surface_tools_are_closed(self, name: str, *, call_id: str) -> dict[str, object]:
        """Refuser tout outil Core demandé par la surface en mode continu.

        Décision 34 : en continu, la surface n'a aucun outil. Le catalogue vide
        (`tools_for(continuous_brain=True) == []`) est la première barrière — elle
        empêche le modèle de *demander* une action. Ce refus est la seconde : un
        fournisseur qui invente un nom d'outil, une session ouverte avec un
        catalogue périmé ou un modèle qui rejoue un appel d'un tour précédent ne
        doivent pas pouvoir exécuter un outil Core par la bande. Sans ce garde,
        n'importe quel nom autre que `claude_task` atteignait `core.call_tool`
        sans la moindre vérification du mode.

        L'échec est bruyant par construction : une trace de niveau `error` porte
        le nom refusé et son code stable, et le fournisseur reçoit une erreur
        d'outil exploitable — jamais un silence, jamais un succès simulé.
        """

        self._trace(
            "tool.refused",
            name,
            level="error",
            data={"call_id": call_id, "code": "surface_tool_forbidden_in_continuous"},
        )
        return {
            "ok": False,
            "status": "refused",
            "spoken": "",
            "code": "surface_tool_forbidden_in_continuous",
            "error": (
                f"L'outil « {name} » n'est pas disponible pour la surface vocale : "
                "en mode continu, aucune action ne passe par elle."
            ),
            "instruction": (
                "Tu ne disposes d'aucun outil. N'annonce ni action, ni échec, ni "
                "résultat : la demande appartient au cerveau Jarvis, qui l'a déjà reçue."
            ),
        }

    def _brain_owns_the_request(self) -> dict[str, object]:
        """Rendre la main tout de suite : le cerveau possède déjà la demande.

        En mode continu, le transcript complet est parti vers Core avant même
        que le modèle de surface n'appelle cet outil. Attendre ici rouvrirait
        tout ce que cette migration ferme : un appel d'outil Realtime tenu
        ouvert pendant des minutes, une session vocale qu'on n'ose plus couper,
        et un travail long dont la survie dépend d'un websocket.

        La surface ne doit rien annoncer sur cette base : elle n'a ni résultat
        ni progression, seulement un accusé (Décisions 02 et 14). Le
        durcissement des instructions du fournisseur relève de la tâche 06.
        """

        return {
            "ok": True,
            "status": "deferred",
            "spoken": "",
            "code": "brain_owns_the_request",
            "instruction": (
                "La demande est déjà prise en charge par le cerveau Jarvis. "
                "N'annonce ni résultat, ni progression, ni succès : la réponse "
                "sera prononcée quand elle existera."
            ),
        }

    async def _call_claude(self, arguments: dict[str, object]) -> dict[str, object]:
        """Router la demande vers Claude, qui est l'agent capable d'agir sur le PC.

        Chemin **legacy uniquement** (Décision 20) : il bloque le tour vocal le
        temps de la tâche. Le mode continu ne l'emprunte plus — c'est le sens de
        la tâche 07 — mais il reste vivant tant que les recettes poste de
        travail n'ont pas validé le mode continu.

        Une panne de Claude ne doit pas casser le tour vocal : elle revient sous
        forme de texte que JARVIS peut prononcer.
        """
        request = str(arguments.get("request") or "").strip()
        if self.claude is None:
            return {"ok": False, "spoken": "L'agent Claude n'est pas configuré sur cette installation.", "code": "claude_not_configured"}
        await self._call(self.on_thinking)
        # Une tâche Claude de plusieurs minutes n'est pas de l'inactivité : sans
        # ce battement, le délai d'activité utile coupe la session vocale avant
        # que le résultat n'ait un endroit où revenir.
        keepalive = asyncio.create_task(self._keep_session_active(), name="jarvis-claude-keepalive")
        try:
            result = await self.claude.ask(request)
        finally:
            keepalive.cancel()
            await asyncio.gather(keepalive, return_exceptions=True)
        self._trace(
            "claude.answer" if result.get("ok") else "claude.failed",
            str(result.get("spoken") or "")[:300],
            level="info" if result.get("ok") else "error",
            data={"code": result.get("code"), "duration_ms": result.get("duration_ms"), "request": request},
        )
        if result.get("ok"):
            self._undelivered_answer = str(result.get("spoken") or "") or None
        return result

    async def _keep_session_active(self) -> None:
        """Battre tant que l'outil travaille, quoi qu'il arrive à la connexion.

        Le ping et le battement d'activité utile sont deux choses distinctes :
        le premier garde le websocket ouvert, le second dit au runtime que
        l'utilisateur attend toujours quelque chose. Arrêter la boucle sur un
        ping raté supprimait le second aussi, et la session mourait quatre-vingt
        -dix secondes plus tard alors que Claude travaillait encore — sans un
        mot, sans une trace, sans que le résultat ait où revenir.
        """
        ping_failed = False
        while True:
            await asyncio.sleep(self.CLAUDE_KEEPALIVE_S)
            await self._call(self.on_addressed)
            keepalive = getattr(self.session, "keepalive", None)
            if keepalive is None or ping_failed:
                continue
            try:
                await keepalive()
            except Exception as exc:
                # On cesse de pinger une connexion morte, mais on continue de
                # battre : c'est la seule chose qui garde la session en vie
                # jusqu'à ce que Claude rende son résultat.
                ping_failed = True
                self._trace(
                    "provider.keepalive_failed",
                    f"Le websocket Realtime ne répond plus pendant la tâche: {exc}",
                    level="warning",
                    data={
                        "conversation_id": self.conversation_id,
                        "code": "realtime_keepalive_failed",
                    },
                )

    async def _append_legacy_user_turn(self, text: str) -> None:
        """Persister un tour utilisateur par l'ancien chemin (mode legacy seul).

        Point de passage **unique** de `append_turn(kind="user")` dans ce module.
        En mode continu, le tour passe par `submit_brain_turn()`, qui persiste et
        dépêche en une seule opération : emprunter les deux chemins écrirait le
        tour deux fois (Décisions 06 et 30).

        La garde rend l'exclusivité mécanique plutôt que documentaire. Si un
        futur chemin continu retombait ici, il échouerait bruyamment au lieu de
        doubler l'écriture en silence.
        """

        if self.continuous:
            raise RuntimeError(
                "append_turn(kind='user') est interdit en mode continuous_brain : "
                "un tour routé vers le cerveau passe par submit_brain_turn() "
                "(Décisions 06 et 30)."
            )
        await self.core.append_turn(self.conversation_id, kind="user", content=text)

    def _brain_correlation_id(self, provider_item_id: str | None) -> str:
        """Corrélation stable d'un tour, dérivée de l'élément du fournisseur.

        La déduplication de Core repose sur `correlation_id` (Décision 24) :
        elle ne sert à rien si la surface en fabrique un nouveau à chaque
        tentative. Un même élément Realtime rejoué — après une reconnexion, par
        exemple — redonne donc exactement la même valeur, et Core reconnaît le
        doublon au lieu de refaire le travail.

        Sans identifiant fournisseur, on retombe sur un identifiant neuf : deux
        « oui » successifs sont deux tours distincts, et les confondre serait
        pire que de perdre un rejeu.
        """

        if provider_item_id:
            return f"realtime:{self.conversation_id}:{provider_item_id}"
        return new_id()

    async def _submit_brain_turn(
        self,
        text: str,
        *,
        provider_item_id: str | None,
        addressing: AddressingDecision = AddressingDecision.ADDRESSED,
        correlation_id: str | None = None,
        presentation_context: dict[str, object] | None = None,
    ) -> bool:
        """Confier un tour utilisateur complet au cerveau possédé par Core.

        Rend la main immédiatement : Core accuse réception, persiste le tour et
        exécute le modèle fort dans sa propre tâche (spec section 4). Le bridge
        n'attend plus rien, donc un mute ne peut plus emporter le travail
        (Décision 11). La suite du tour — parole finale, progression — revient
        par `/v1/events`, hors de ce bridge (tâche 08).

        Rend `True` si Core a pris le tour, `False` s'il l'a refusé. Un refus
        n'interrompt jamais la session vocale : le tour est perdu, la voix
        continue, et la trace dit pourquoi.

        `interrupted_speech_id` ne vaut que pour ce tour-ci : il est consommé,
        y compris quand Core refuse le tour. Le traîner sur le tour suivant
        ferait croire au cerveau que l'utilisateur a coupé une phrase qu'il a
        en réalité laissée finir.

        `addressing` transporte ce que la surface a cru, sans le décider à la
        place du cerveau (Décision 44) : `ADDRESSED` par défaut, `UNCERTAIN`
        quand la phrase est complète mais que rien ne dit qu'elle visait
        JARVIS. La marque suit le tour jusqu'à Core et jusqu'aux traces ; elle
        ne change rien au chemin d'ingress, qui reste unique.

        `correlation_id` : déjà calculée par l'appelant quand le tour a été
        ouvert en PRESENTATION **avant** d'être soumis (Slice 04, P3) — le tour
        ouvert et le tour soumis doivent porter la même identité. Absente, elle
        est dérivée ici, comme avant.

        `presentation_context` (Slice 05, P4) : la projection du tour ouvert,
        déjà validée (`_presentation_brain_context`). Transmise **seulement si
        elle est donnée** : sans elle, l'appel à Core est celui d'avant, mot
        pour mot. Sa taille entre dans la trace, jamais son contenu.
        """

        correlation_id = correlation_id or self._brain_correlation_id(provider_item_id)
        interrupted_speech_id, self._interrupted_speech_id = self._interrupted_speech_id, None
        base = {
            "conversation_id": self.conversation_id,
            "session_id": str(getattr(self.session, "session_id", "")) or None,
            "correlation_id": correlation_id,
            "addressing": addressing.value,
            "provider_item_id": provider_item_id,
            "interrupted_speech_id": interrupted_speech_id,
        }
        extra: dict[str, object] = {}
        if presentation_context is not None:
            extra["presentation_context"] = presentation_context
            base["presentation_context_chars"] = len(
                json.dumps(presentation_context, ensure_ascii=False, separators=(",", ":")))
        try:
            acceptance = await self.core.submit_brain_turn(
                self.conversation_id,
                content=text,
                correlation_id=correlation_id,
                source="realtime",
                addressing=addressing.value,
                provider_item_id=provider_item_id,
                interrupted_speech_id=interrupted_speech_id,
                **extra,
            )
        except CoreProtocolError as exc:
            if exc.status == 400 and presentation_context is not None:
                # Rework Slice 05, B4 : décalage de version. Un Core d'avant la
                # Slice 05 (ou dont la forme close a bougé) refuse le bloc, et
                # avec lui **le tour** : la demande de l'utilisateur serait
                # perdue pour une affaire de contexte. Un seul nouvel essai,
                # sans contexte, sous la même corrélation. Il ne peut pas
                # doubler le tour : le 400 vient de la lecture du corps
                # (`server._presentation_context`), avant `brain.submit`, donc
                # rien n'a été persisté ; et si un Core avait persisté, la même
                # corrélation ferait du nouvel essai un doublon
                # (`_find_duplicate`, `duplicate=True`), ni repersisté ni
                # redépêché. Le code seulement dans la trace, jamais le texte.
                self._trace(
                    "voice.presentation_context_rejected_by_core",
                    "Core a refusé le contexte de séance : le tour repart sans lui",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "correlation_id": correlation_id,
                          "code": "presentation_context_rejected_by_core", "status": exc.status,
                          "core_code": exc.code},
                )
                # Rendre l'identifiant d'interruption à ce tour-ci : il est
                # consommé par l'appel, et le nouvel essai est le même tour.
                self._interrupted_speech_id = interrupted_speech_id
                return await self._submit_brain_turn(
                    text, provider_item_id=provider_item_id, addressing=addressing,
                    correlation_id=correlation_id, presentation_context=None,
                )
            # 503 : Core s'arrête. Aucune boucle de reprise n'existe côté
            # surface, donc ce tour-là est perdu ; mais la corrélation est
            # déterministe, si bien qu'un rejeu du même élément par le
            # fournisseur serait accepté une seule fois par un Core revenu.
            deferred = exc.status == 503
            # Un tour refusé n'a pas de latence d'acceptation : la marque est
            # abandonnée plutôt que léguée au tour suivant, qu'elle ferait
            # paraître arbitrairement lent.
            self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
            self._trace(
                "voice.brain_turn_deferred" if deferred else "voice.brain_turn_rejected",
                f"Core a refusé le tour cerveau: {exc}",
                level="warning" if deferred else "error",
                data={**base, "status": exc.status, "code": exc.code,
                      **({} if deferred else self._turn_rejected_event(correlation_id, code=exc.code,
                                                                        error_class=type(exc).__name__,
                                                                        status=exc.status))},
            )
            return False
        except Exception as exc:
            # Panne de transport vers Core : tracée, jamais silencieuse.
            self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
            self._trace(
                "voice.brain_turn_rejected",
                f"Le tour cerveau n'a pas pu être soumis: {type(exc).__name__}: {exc}",
                level="error",
                data={**base, "code": "brain_turn_transport_error",
                      **self._turn_rejected_event(correlation_id, code="brain_turn_transport_error",
                                                  error_class=type(exc).__name__)},
            )
            return False
        payload = acceptance if isinstance(acceptance, dict) else {}
        # Le contexte est-il **parti** avec le tour accepté ? Faux après le
        # nouvel essai sans contexte (B4) : la trace du tour adressé ne doit
        # pas affirmer une projection que Core n'a pas reçue.
        self._last_submit_context_delivered = presentation_context is not None
        self._admit_canonical_transcript(provider_item_id, source_correlation_id=correlation_id)
        self._last_correlation_id = correlation_id
        self._record_turn_evidence(correlation_id=correlation_id, text=text, addressing=addressing.value)
        # Core a pris le tour : à partir d'ici et jusqu'à la parole de ce
        # tour-là, JARVIS tient la main sans un mot. C'est la fenêtre pendant
        # laquelle l'interruption n'existait pas (19/09/2026).
        self._brain_floor_correlation = correlation_id
        self._brain_floor_at = self._clock()
        self._trace(
            "voice.brain_turn_submitted",
            text[:300],
            data={
                **base,
                "turn_id": payload.get("turn_id"),
                "revision": payload.get("revision"),
                # Un doublon n'est pas une erreur : Core a reconnu un rejeu et
                # n'a ni repersisté ni redépêché le tour.
                "duplicate": bool(payload.get("duplicate")),
            },
        )
        # Mesure 2 : elle se joint par `correlation_id`, la clé que Core a
        # acceptée, et rappelle le segment de parole pour se relier à la
        # mesure 1 du même tour.
        self._latency.measure(
            LATENCY_BRAIN_TURN_ACCEPTED,
            self.conversation_id,
            kind=LATENCY_BRAIN_TURN_ACCEPTED_KIND,
            data={
                "conversation_id": self.conversation_id,
                "session_id": str(getattr(self.session, "session_id", "")) or None,
                "correlation_id": correlation_id,
                "turn_id": payload.get("turn_id"),
                "segment_id": self._speech_segment_id,
                "duplicate": bool(payload.get("duplicate")),
            },
        )
        return True

    def _input_metrics(self) -> dict[str, object]:
        return {
            "conversation_id": self.conversation_id,
            "input_device": self.audio.input_device,
            "captured_bytes": self.audio.captured_bytes,
            "sent_bytes": self.audio.sent_bytes,
            "sent_duration_ms": round(self.audio.sent_bytes * 1000 / (self.audio.sample_rate * 2), 1),
        }

    async def _close_input(self) -> None:
        """Stop capturing and drain the pump so no block is lost or sent late."""
        await self.audio.stop_input()
        input_task, self._input_task = self._input_task, None
        if input_task is not None:
            await input_task

    async def submit_input(self) -> bool:
        if self._input_submitted:
            return False
        if self._input_task is None:
            self._trace(
                "voice.input_skipped",
                "Microphone input is not ready for submission",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "audio_input_not_ready"},
            )
            return False
        self._input_submitted = True
        self._trace(
            "voice.input_submit_requested",
            "Manual input submission requested",
            data={"conversation_id": self.conversation_id},
        )
        await self._call(self.on_thinking)
        await self._close_input()
        metrics = self._input_metrics()
        if not await self.session.finish_input():
            self._trace(
                "voice.input_skipped",
                "Recorded input is too short to submit",
                level="warning",
                data={**metrics, "code": "audio_input_too_short"},
            )
            return False
        self._trace(
            "voice.input_submitted",
            "Manual input commit and response request sent",
            data=metrics,
        )
        return True

    # -- boucle d'évènements ----------------------------------------------------

    async def wait_idle(self) -> None:
        """Attendre que tout ce qui a été reçu du fournisseur soit traité.

        Audio joué compris. Les tests, qui injectent leurs évènements d'un bloc,
        s'en servent pour retrouver l'enchaînement du temps réel.
        """

        await self._idle.wait()

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _begin_item(self) -> None:
        self._unfinished += 1
        self._idle.clear()

    def _finish_item(self) -> None:
        self._unfinished = max(0, self._unfinished - 1)
        if self._unfinished == 0:
            self._idle.set()

    def _post(self, kind: str, item: object = None) -> None:
        """Déposer un signal local dans la boîte de la tâche principale."""

        inbox = self._inbox
        if inbox is None:
            return
        self._begin_item()
        inbox.put_nowait((kind, item, None))

    def _on_capture_signal(self, signal: str) -> None:
        """Rappel de la capture duplex, appelé sur la boucle asyncio."""

        if signal == NEAR_END_SIGNAL:
            self._post("near_end")
        elif signal == USER_VOICE_SIGNAL and self.barge_in_authority is not BargeInAuthority.OWNER:
            # Solo Owner : une voix captée n'est pas forcément celle du
            # propriétaire ; c'est son candidat local (`_local_speech`) qui compte.
            self._post("user_voice")
        elif signal == OWNER_REPLAY_SIGNAL:
            self._post("owner_replay")
        elif signal == OWNER_REPLAY_DROPPED_SIGNAL:
            self._post("owner_replay_dropped")

    def _dispatch(self, event: ProtocolEnvelope) -> None:
        """Aiguiller un évènement fournisseur dès réception, sans jamais attendre."""

        assert self._inbox is not None and self._playout is not None
        self._begin_item()
        message_type = event.message_type
        payload = event.payload or {}
        if message_type in {"realtime.audio", "realtime.output_started"} and getattr(self.session, "playback_suppressed", False):
            self._finish_item()
            return
        if message_type == "realtime.audio":
            identity = self._output_identity(payload)
            if identity is not None and identity not in self._received_outputs:
                if getattr(self.session, "audio_observation_starts_output", False):
                    self._note_output_received(payload, audio=False)
                else:
                    self._trace("audio.output_rejected", "PCM has no live declared output",
                                data={"code": "audio_output_not_live", "output_id": payload.get("output_id")})
                    self._finish_item()
                    return
            output_id = _optional_text(payload.get("output_id")) or identity
            if output_id is not None and output_id not in self._provider_pcm_outputs:
                if len(self._provider_pcm_outputs) >= 256:
                    self._provider_pcm_outputs.pop()
                self._provider_pcm_outputs.add(output_id)
                started = self._speech_segment_started_at
                elapsed = None if started is None else round(max(0.0, self._clock() - started) * 1000, 1)
                self._trace("voice.latency.provider_first_pcm", "First provider PCM received", data={
                    "conversation_id": self.conversation_id,
                    "session_id": str(getattr(self.session, "session_id", "")) or None,
                    "segment_id": self._speech_segment_id,
                    "speech_id": _optional_text(payload.get("speech_id")),
                    "output_id": output_id,
                    "elapsed_ms": elapsed,
                    "delivery_boundary": "provider_pcm_received",
                })
        if self._captions is not None and message_type in CAPTION_EVENTS:
            # Copie pour les sous-titres, dans la file de lecture : affichée quand l'audio reçu avant elle a été
            # joué. L'évènement lui-même suit son chemin habituel ci-dessous.
            self._enqueue_playout("caption", event)
        if message_type in {"realtime.audio", "realtime.output_started"}:
            self._note_output_received(payload, audio=message_type == "realtime.audio")
        if message_type == "realtime.audio":
            self._queued_audio += 1
            self._enqueue_playout("audio", event)
        elif message_type in ORDERED_OUTPUT_EVENTS:
            if message_type == "realtime.response_done" and callable(getattr(self.session, "playback_manifest", None)):
                self._device_fence_pending += 1
            if message_type == "realtime.assistant_transcript":
                # Retenu dès réception : l'écho de cette phrase peut revenir au
                # micro avant qu'elle ait fini de jouer.
                self._echo.remember(str(payload.get("text") or ""), key=self._output_identity(payload))
            self._enqueue_playout("event", event)
        elif self.continuous and (self._queued_audio > 0 or self._device_fence_pending > 0):
            # De l'audio reçu avant cet évènement n'est pas encore joué : il
            # passe devant, sinon la parole de l'utilisateur attendrait la fin
            # de la phrase qu'elle doit couper. Le legacy, half-duplex, n'a
            # rien à couper : il garde l'ordre strict du flux.
            self._inbox.put_nowait(("urgent", event, None))
        else:
            # Rien ne joue : l'ordre du flux est respecté à la lettre.
            self._enqueue_playout("event", event)

    def _enqueue_playout(self, kind: str, item: object) -> None:
        assert self._playout is not None
        self._playout.put_nowait((self._next_seq(), kind, item))

    def _note_output_received(self, payload: dict[str, object], *, audio: bool) -> None:
        """Tenir, dès réception, les sorties que le fournisseur a commencées.

        La lecture ne les découvre qu'en les jouant : un barge-in qui survient
        entre-temps doit pourtant pouvoir couper une sortie dont aucun bloc
        n'est encore sorti, et mettre ses blocs à venir sur liste noire.
        """

        identity = self._output_identity(payload)
        if identity is None:
            return
        self._live_output_quiescent = False
        if identity in self._terminal_outputs:
            return
        entry = self._received_outputs.setdefault(
            identity,
            {"output_id": _optional_text(payload.get("output_id")), "speech_id": _optional_text(payload.get("speech_id")), "audio_ms": 0.0},
        )
        if audio:
            self._live_output_generation += 1
            # Taille décodée d'un base64 : 3 octets pour 4 caractères, int16 mono.
            size = len(base64.b64decode(str(payload.get("pcm_b64") or ""), validate=True))
            rate = int(getattr(self.audio, "output_sample_rate", 24000) or 24000)
            entry["audio_ms"] = float(entry["audio_ms"]) + size * 1000.0 / (rate * 2)
        while len(self._received_outputs) > 32:
            self._received_outputs.pop(next(iter(self._received_outputs)))

    def output_pending(self, output_id: str) -> bool:
        """Une sortie reçue n'a-t-elle pas encore fini d'être jouée ici ?

        Lu par l'ordonnanceur : le fournisseur a fini de *générer* bien avant
        que le haut-parleur ait fini de *jouer*, et seul le bridge le sait.
        """

        return any(entry.get("output_id") == output_id for entry in self._received_outputs.values())

    def live_output_busy(self) -> bool:
        """Du son est-il encore en lecture ici (file, périphérique, sortie Live non quiescente) ?"""

        return bool(not self._live_output_quiescent or self._playing or self._queued_audio > 0)

    def live_idle_evidence(self):
        """Current local microphone/device evidence for Live idle policy."""
        from jarvis.domain.live_idle import LiveIdleEvidence
        return LiveIdleEvidence(
            sensor_known=bool(getattr(self.audio, "input_evidence_available", False)),
            device_known=bool(getattr(self.audio, "output_evidence_available", False)),
            user_speaking=bool(
                self._user_speaking or self._local_speech or self._barge_pending
                or (self._user_voice and self._clock() - self._user_voice_at < self.USER_VOICE_RELEASE_S)
                or (self.barge_in_authority is not BargeInAuthority.OWNER
                    and getattr(self.audio, "input_speech_active", False))
            ),
            output_pending=bool(
                not self._live_output_quiescent or self._playing
                or self._queued_audio > 0 or self._device_fence_pending > 0
                or self._unfinished > 0
            ),
        )

    async def _read_provider(self, events) -> None:  # noqa: ANN001
        """Tâche de lecture du flux fournisseur.

        La fin du flux et une connexion perdue passent par la file de lecture :
        elles ne sont traitées qu'une fois l'audio déjà reçu joué, comme avant.
        Toute autre panne remonte aussitôt à la tâche principale.
        """

        assert self._inbox is not None and self._playout is not None
        try:
            async for event in events:
                self._dispatch(event)
        except ConnectionError as exc:
            self._begin_item()
            self._enqueue_playout("disconnected", exc)
        except Exception as exc:
            self._begin_item()
            self._inbox.put_nowait(("failed", exc, None))
        else:
            self._begin_item()
            self._enqueue_playout("end", None)

    async def _play_out(self) -> None:
        """Tâche de lecture : l'audio dans l'ordre, puis ce qui le suivait."""

        assert self._inbox is not None and self._playout is not None
        while True:
            seq, kind, item = await self._playout.get()
            if kind == "caption":
                self._show_caption(seq, item)
                continue
            if kind == "audio":
                try:
                    await self._play_audio(seq, item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._post("failed", exc)
                    return
                finally:
                    self._queued_audio = max(0, self._queued_audio - 1)
                    self._finish_item()
                if (getattr(self.session, "requires_local_quiescence_without_output_final", False)
                        and self._queued_audio == 0):
                    # Live has no response.done. A checked native drain proves
                    # only device quiescence; later frames may reopen output.
                    drain = getattr(self.audio, "confirm_live_output_quiescence", None)
                    if callable(drain):
                        generation = self._live_output_generation
                        self._live_output_quiescent = bool(await drain())
                        if self._live_output_quiescent and self._queued_audio == 0:
                            await self._note_live_output_quiescent()
                        elif self._queued_audio == 0:
                            token = getattr(self.audio, "live_output_drain_token", None)
                            wait_late = getattr(self.audio, "wait_live_output_quiescence", None)
                            if type(token) is int and callable(wait_late):
                                if self._live_drain_reconcile is not None:
                                    self._live_drain_reconcile.cancel()
                                self._live_drain_reconcile = asyncio.create_task(
                                    self._reconcile_live_output_drain(token, generation, wait_late),
                                    name="jarvis-live-output-drain-reconcile",
                                )
                continue
            # Évènement ordonné : la tâche principale le traite, et la lecture
            # attend qu'elle ait fini — l'état qu'il pose (`_playing`, curseur)
            # doit précéder l'audio de la sortie suivante.
            if kind == "event" and item.message_type == "realtime.response_done":
                try:
                    await self._complete_device_output(item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._post("failed", exc)
                    self._finish_item()
                    return
                finally:
                    self._device_fence_pending = max(0, self._device_fence_pending - 1)
            done = asyncio.Event()
            self._inbox.put_nowait((kind, item, done))
            await done.wait()
            if kind in {"end", "disconnected"}:
                return

    def _show_caption(self, seq: int, event: ProtocolEnvelope) -> None:
        """Écrire le sous-titre de ce que Maestro prononce maintenant ; jamais au prix de la lecture."""

        payload = event.payload or {}
        if self._captions is None or seq <= self._drop_audio_before or self._output_was_interrupted(payload):
            return
        try:
            self._captions.observe(event.message_type, payload)
        except Exception as exc:  # noqa: BLE001 - argued: a subtitle never stops the voice; said once per session
            if not self._caption_failed:
                self._caption_failed = True
                self._trace("voice.caption_failed", f"Sous-titre de Maestro non écrit : {type(exc).__name__}: {exc}",
                            level="warning", data={"code": "caption_write_failed",
                                                   "exception_type": type(exc).__name__})

    def _clear_captions(self, *, cut: bool) -> None:
        if self._captions is None:
            return
        try:
            if cut:
                self._captions.cut(set(self._received_outputs) | {self._live_output_identity or ""})
            else:
                self._captions.clear()
        except Exception as exc:  # noqa: BLE001 - argued: same rule as `_show_caption`
            self._trace("voice.caption_failed", f"Sous-titre de Maestro non effacé : {type(exc).__name__}: {exc}",
                        level="warning", data={"code": "caption_clear_failed", "exception_type": type(exc).__name__})

    async def _reconcile_live_output_drain(
        self,
        token: int,
        generation: int,
        wait_late: Callable[[int], Awaitable[bool]],
    ) -> None:
        """Apply a late device proof only to the unchanged queued byte tail."""

        try:
            quiescent = await wait_late(token)
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        if (
            quiescent
            and self._inbox is not None
            and generation == self._live_output_generation
            and self._queued_audio == 0
        ):
            await self._note_live_output_quiescent()

    async def _note_live_output_quiescent(self) -> None:
        """Le périphérique s'est tu : sur le fil Live, c'est la seule fin de parole.

        GPT-Live n'émet aucun évènement de fin de sortie — ni `response.done`,
        ni `audio_done`. Le bridge ne pouvait donc appeler que `on_speaking`,
        et la surface restait sur « JARVIS parle » pour le reste de la
        session : le dernier émetteur de couleur était à jamais un bloc audio.
        On rend l'écran ici, exactement là où le fournisseur, quand il sait
        conclure, le ferait par `on_response_done`.

        C'est aussi la fin de parole de la bouche (Slice 02) : le fait est
        relayé à l'ordonnanceur (`LIVE_OUTPUT_QUIESCENT` par `on_output_event`),
        qui conclut la parole en cours après `live_completion_grace_ms` sans
        audio repris (`LIVE_OUTPUT_AUDIBLE`, relayé par `_note_first_audio`).
        Appelé après chaque drain natif prouvé, ou par sa réconciliation tardive
        (`_reconcile_live_output_drain`) ; jamais une preuve de texte entendu.
        """

        self._live_output_quiescent = True
        self._playing = False
        self._received_outputs.clear()
        self._live_audible_relayed = False
        # Only mouth-release evidence the Live wire has: the scheduler turns it
        # into a completion after `live_completion_grace_ms` of silence
        # (`SpeechScheduler.note_output_event`). Relayed before the surface
        # rest, whose failure must not cost the mouth its release.
        await self._notify_output(ProtocolEnvelope(message_type=LIVE_OUTPUT_QUIESCENT,
                                                   payload={"output_id": None}))
        # JARVIS vient de parler : la conversation est engagée, exactement
        # comme à la fin d'une sortie sur le fil classique, où
        # `realtime.response_done` rafraîchit cette horloge (plus bas). Le fil
        # Live n'émet pas cet évènement, et n'émet pas non plus de
        # transcription finale : sur ce fil, AUCUN des points qui réarment
        # `_last_engaged` n'est jamais atteint. Il reste donc à l'heure du
        # réveil, la fenêtre d'engagement expire une fois pour toutes, et
        # `_rest_surface` rend la veille (bleu) au lieu de l'écoute (vert)
        # pour le reste de la session — quoi que l'utilisateur dise ensuite.
        self._last_engaged = self._clock()
        try:
            await self._rest_surface()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # La couleur de l'orbe est un confort ; la lecture audio ne l'est
            # pas. Un bus de signaux en échec ne doit pas tuer la tâche de
            # lecture, sinon une écriture disque ratée rendrait JARVIS muet.
            self._trace(
                "voice.live.surface_rest_failed",
                "Retour de surface impossible après la quiescence locale",
                level="warning",
                data={"conversation_id": self.conversation_id,
                      "code": "live_surface_rest_failed",
                      "exception_type": type(exc).__name__},
            )

    async def _complete_device_output(self, event: ProtocolEnvelope) -> None:
        manifest_for = getattr(self.session, "playback_manifest", None)
        observe = getattr(self.session, "observe_device_completion", None)
        complete = getattr(self.audio, "complete_output", None)
        if (event.payload.get("status") != "completed" or self._output_was_interrupted(event.payload)
                or not callable(manifest_for) or not callable(observe) or not callable(complete)):
            return
        manifest = manifest_for(event.payload)
        if manifest is not None:
            proof = await complete(manifest)
            observe(manifest, proof)

    async def _play_audio(self, seq: int, event: ProtocolEnvelope) -> None:
        self._response_had_audio = True
        if seq <= self._drop_audio_before or self._output_was_interrupted(event.payload):
            # Reçu avant le barge-in, ou encore émis par le fournisseur pour la
            # phrase coupée : le jouer remettrait du son après que
            # l'utilisateur a repris la parole, et le créditer fausserait la
            # troncature.
            return
        admission = self.output_admission(str(event.payload.get("output_id"))) if self.output_admission else None
        if admission is not None and admission.state is OutputAdmissionState.INVALIDATED:
            observe = getattr(self.session, "observe_playback", None)
            if callable(observe):
                observe(event.payload, played_ms=0, written_ms=0, terminal=True)
            return
        self._track_playback_output(event)
        output_id = _optional_text(event.payload.get("output_id")) or self._output_identity(event.payload)
        if output_id is not None and output_id not in self._playback_attempted_outputs:
            if len(self._playback_attempted_outputs) >= 256:
                self._playback_attempted_outputs.pop()
            self._playback_attempted_outputs.add(output_id)
            started = self._speech_segment_started_at
            elapsed = None if started is None else round(max(0.0, self._clock() - started) * 1000, 1)
            self._trace("voice.latency.playback_attempted", "First local playback attempt", data={
                "conversation_id": self.conversation_id,
                "session_id": str(getattr(self.session, "session_id", "")) or None,
                "segment_id": self._speech_segment_id,
                "speech_id": _optional_text(event.payload.get("speech_id")),
                "output_id": output_id,
                "elapsed_ms": elapsed,
                "delivery_boundary": "before_device_write",
            })
        if admission is None:
            await self._call(self.on_speaking)
            if self._output_was_interrupted(event.payload):
                return
            wrote = await self.audio.play_b64(str(event.payload.get("pcm_b64") or ""))
            if wrote is not False:
                await self._note_first_audio(event)
        else:
            if admission.state is OutputAdmissionState.RESERVED:
                ready = getattr(self.audio, "wait_output_ready", None)
                if callable(ready) and not await ready(admission):
                    self._canonical_playback(event.payload, terminal=True)
                    return
                await self._call(self.on_speaking)
            wrote = await self.audio.play_b64_guarded(str(event.payload.get("pcm_b64") or ""), admission)
            if wrote:
                # Device accepted bytes. This is neither a drain nor heard-text evidence.
                await self._note_first_audio(event)
        self._canonical_playback(event.payload)

    def _canonical_playback(self, payload: dict, *, terminal: bool = False) -> None:
        observe = getattr(self.session, "observe_playback", None)
        if callable(observe):
            played = getattr(self.audio, "played_output_ms", None)
            written = getattr(self.audio, "written_output_ms", None)
            get_cursor = getattr(self.audio, "playback_cursor", None)
            cursor = get_cursor() if callable(get_cursor) else None
            same_output = cursor is not None and (
                (payload.get("response_id") and cursor.provider_response_id == payload.get("response_id"))
                or cursor.speech_id in {payload.get("speech_id"), payload.get("output_id")})
            if not same_output:
                played = written = None  # Another device epoch cannot credit this output.
            observe(payload, played_ms=played if type(played) is int else None,
                    written_ms=written if type(written) is int else None, terminal=terminal)

    async def _consume(self, events) -> None:  # noqa: ANN001
        """Traiter le flux du fournisseur.

        Une connexion perdue est une fin de vie normale, pas une panne : le
        websocket Realtime peut être fermé pendant qu'un outil lent travaille.
        Laisser l'exception remonter tuait tout le processus Voice alors que le
        tour venait de réussir.

        Voir la docstring de la classe pour le partage entre les trois tâches.
        """

        self._inbox, self._playout = asyncio.Queue(), asyncio.Queue()
        self._unfinished = 0
        self._live_audible_relayed = False
        self._idle.set()
        detach_owner = self._attach_owner_source()
        reader = asyncio.create_task(self._read_provider(events), name="jarvis-realtime-reader")
        player = asyncio.create_task(self._play_out(), name="jarvis-realtime-playout")
        try:
            while True:
                kind, item, done = await self._inbox.get()
                try:
                    if kind == "end":
                        return
                    if kind == "disconnected":
                        await self._note_disconnected(item)
                        return
                    if kind == "failed":
                        raise item
                    if kind == "near_end":
                        await self._on_near_end()
                    elif kind == "user_voice":
                        await self._note_user_voice(local=True)
                    elif kind == "user_voice_check":
                        await self._check_user_voice()
                    elif kind == "barge_timeout":
                        await self._on_barge_timeout(item)
                    elif kind == "barge_sustain":
                        await self._on_barge_sustain(item)
                    elif kind == "owner_state":
                        await self._on_owner_state(item)
                    elif kind == "owner_replay":
                        self._on_owner_replay()
                    elif kind == "owner_replay_dropped":
                        self._on_owner_replay_dropped()
                    elif kind == "owner_lost":
                        await self._on_owner_lost(item)
                        return
                    elif kind == "event_interrupt":
                        item["cut"] = await self._on_event_interrupt(item["reason"])
                    elif await self._handle_event(item):
                        return
                except ConnectionError as exc:
                    # Écrire sur un websocket qui se ferme (résultat d'outil,
                    # annulation) : même fin de vie qu'une lecture coupée.
                    await self._note_disconnected(exc)
                    return
                finally:
                    if done is not None:
                        done.set()
                    self._finish_item()
        finally:
            self._detach_owner_source(detach_owner)
            if self._live_drain_reconcile is not None:
                self._live_drain_reconcile.cancel()
                await asyncio.gather(self._live_drain_reconcile, return_exceptions=True)
                self._live_drain_reconcile = None
            for task in (reader, player):
                task.cancel()
            await asyncio.gather(reader, player, return_exceptions=True)
            self._inbox = self._playout = None
            self._clear_captions(cut=False)
            self._unfinished = 0
            self._queued_audio = 0
            self._device_fence_pending = 0
            self._idle.set()

    async def _note_disconnected(self, exc: object) -> None:
        self._trace(
            "provider.disconnected",
            f"Connexion Realtime perdue: {exc}",
            level="warning",
            data={"code": "realtime_disconnected", "conversation_id": self.conversation_id},
        )
        await self._rescue_undelivered_answer()

    # -- barge-in en deux temps ----------------------------------------------

    def _output_live(self) -> bool:
        """JARVIS parle, ou a reçu de l'audio qu'il n'a pas encore joué."""

        return self._playing or self._queued_audio > 0

    def _brain_floor(self) -> bool:
        """Le cerveau tient la main sans parler : il réfléchit à un tour parti d'ici.

        Vrai du `submit_brain_turn()` accepté jusqu'à la parole de ce tour (ou
        son abandon), et jamais au-delà de `THINKING_FLOOR_MAX_S` : un cerveau
        qui n'a rien dit de la journée ne doit pas laisser le micro armé sur une
        conversation en veille.
        """

        if not self.continuous or self._brain_floor_correlation is None:
            return False
        return self._clock() - self._brain_floor_at < THINKING_FLOOR_MAX_S

    def _floor_live(self) -> bool:
        """JARVIS a la main : il parle, **ou** il réfléchit.

        C'est la porte du barge-in depuis le 19/09/2026. Elle ne relâche
        aucune preuve — voir `_confirm_sustained_barge_in` — elle dit seulement
        qu'il y a quelque chose à reprendre. Auparavant, seul `_output_live()`
        la gardait : un cerveau silencieux ne pouvait pas être interrompu, et
        l'utilisateur n'avait qu'à attendre.
        """

        return self._output_live() or self._brain_floor()

    def _release_brain_floor(self) -> str | None:
        """Rendre la main tenue par le cerveau, et dire quel tour la tenait."""

        correlation_id, self._brain_floor_correlation = self._brain_floor_correlation, None
        self._brain_floor_at = 0.0
        return correlation_id

    def _set_output_gain(self, gain: float) -> None:
        setter = getattr(self.audio, "set_output_gain", None)
        if setter is not None:
            setter(gain)

    def _near_end_levels(self) -> dict[str, object]:
        """Niveaux du détecteur, préfixés `near_`, pour une trace de barge-in.

        Vide sans capture duplex. C'est le seul endroit d'où l'on voit, sur un
        poste réel, pourquoi l'écho des haut-parleurs a franchi la marge : le
        plancher, le couplage appris, et de combien la trame l'a dépassé.
        """

        snapshot = getattr(self.audio, "near_end_diagnostics", None)
        levels = snapshot() if snapshot is not None else None
        return {f"near_{key}": value for key, value in levels.items()} if levels else {}

    def _local_decides_barge_in(self) -> bool:
        """Point de décision unique : la voix mesurée localement coupe-t-elle seule ?

        Vrai en salle ouverte quand le réglage vaut « local » : le fil GPT-Live
        n'émet jamais `speech_started`, attendre sa confirmation ne peut pas
        aboutir. La preuve exigée (voix proche cumulée, marge d'énergie sur
        l'écho, silence toléré) reste celle de `_decide_sustained_barge_in`.
        Solo Owner garde son autorité propre : jamais concerné.
        """

        return (self.barge_in_decider == BARGE_IN_DECIDER_LOCAL
                and self.barge_in_authority is BargeInAuthority.ACOUSTIC)

    def _barge_in_allowed(self) -> bool:
        """Le VAD du fournisseur a-t-il pu entendre autre chose que l'écho ?

        Sans garde d'écho (pile de test, capture brute), il n'y a pas d'autre
        témoin : on le croit, comme avant. Avec la garde, le fournisseur ne
        reçoit le micro pendant que JARVIS parle que si la capture locale a
        entendu l'utilisateur ; un `speech_started` garde fermée ne peut venir
        que de ce qui a précédé la fermeture, ou de l'écho.
        """

        if not getattr(self.audio, "has_echo_guard", False):
            return True
        return bool(getattr(self.audio, "echo_guard_open", True)) or self._barge_pending

    async def _on_near_end(self) -> None:
        """Ouvrir un candidat acoustique sans modifier la sortie audible.

        Capture et pré-roll restent réactifs. La confirmation fournisseur
        autorise la coupure en salle ouverte ; le timeout referme le candidat.
        Solo Owner conserve son autorité locale : candidat sans duck ni coupure,
        confirmation du propriétaire seule habilitée à interrompre.
        """

        if not self.continuous or not self._floor_live():
            return
        if self.barge_in_authority is BargeInAuthority.OWNER:
            # Solo Owner configuré : jamais la règle acoustique, même
            # vérificateur perdu — l'entrée est alors refermée (tâche 07).
            if self._owner_authority():
                self._note_owner_candidate()
            return
        if self._barge_pending:
            return
        if self._user_speaking or self._local_decides_barge_in():
            # Le VAD du fournisseur est déjà en parole -- ou, en décision
            # locale, on ne l'attend pas. Seul, le VAD n'est pas une
            # preuve : l'écho de JARVIS le déclenche aussi. La parole doit durer.
            self._barge_pending = True
            self._barge_pending_ducked = False
            self._barge_pending_token += 1
            self._open_barge_candidate()
            await self._confirm_sustained_barge_in()
            return
        self._barge_pending = True
        self._barge_pending_ducked = False
        self._barge_pending_token += 1
        self._open_barge_candidate()
        token = self._barge_pending_token
        self._trace(
            "voice.barge_in_pending",
            "Parole locale candidate : volume inchangé, confirmation attendue",
            data={"conversation_id": self.conversation_id, "authority": self.barge_in_authority.value,
                  **self._near_end_levels()},
        )
        asyncio.get_running_loop().call_later(self.barge_in_confirm_s, self._post, "barge_timeout", token)

    #: Délai, depuis l'ouverture du dernier candidat acoustique, pendant lequel
    #: la transcription de l'entrée vaut confirmation. Mesuré le 12/12/2026 sur
    #: GPT-Live : « C'est bon » transcrit 1,47 s après le candidat.
    TRANSCRIPT_BARGE_IN_WINDOW_S = 2.5
    #: Lettres transcrites exigées avant de couper (« stop » en a quatre).
    TRANSCRIPT_BARGE_IN_MIN_LETTERS = 3
    #: Séance à garde de parole (`floor_guard`, Slice 13) : un mot transcrit seul ne coupe qu'à partir de dix lettres (deux mots suffisent).
    FLOOR_GUARD_BARGE_IN_MIN_LETTERS = 10
    #: Ce que JARVIS a dit récemment, en caractères, pour reconnaître l'écho transcrit.
    RECENT_ASSISTANT_TEXT_CHARS = 600

    def _open_barge_candidate(self) -> None:
        self._barge_candidate_at = asyncio.get_running_loop().time()
        self._barge_user_text = ""

    @staticmethod
    def _letters(text: str) -> str:
        return "".join(char for char in fold_text(text) if char.isalnum())

    def _note_assistant_text(self, text: str) -> None:
        if text:
            self._recent_assistant_text = (self._recent_assistant_text + text)[-self.RECENT_ASSISTANT_TEXT_CHARS:]

    async def _transcript_barge_in(self, text: str) -> None:
        """La transcription de l'entrée arrive pendant que JARVIS parle : couper ?

        Sur le fil GPT-Live, aucun `speech_started` ne vient jamais confirmer un
        candidat acoustique ; la décision locale seule échoue quand l'annulation
        d'écho du poste étouffe la voix proche (12/12/2026 : « C'est bon, c'est
        ok ça » transcrit, et 33 s de réponse jouées jusqu'au bout). Des mots
        transcrits sont une preuve plus forte qu'un VAD : on coupe, à deux
        conditions. Un candidat acoustique récent doit avoir ouvert la garde
        (sinon le fournisseur n'a pu entendre que l'écho d'avant la garde), et
        ces mots ne doivent pas être ceux que JARVIS vient de prononcer.
        """

        if not text or not self.continuous or not self._floor_live() or not self._output_live():
            return
        if self.barge_in_authority is not BargeInAuthority.ACOUSTIC:
            return
        opened = self._barge_candidate_at
        now = asyncio.get_running_loop().time()
        # Slice 13 : la voix ne coupe que sur la VRAIE voix de la personne. Le 17/12/2026 à 10:47:21, une transcription fantôme
        # (« doute », 5 lettres, aucun candidat acoustique) coupait la voix, qui disait « oui je vous écoute » à quelqu'un qui n'avait
        # rien dit. Un mot transcrit seul ne suffit donc pas : il faut le candidat acoustique (la capture proche a entendu une voix,
        # le volume est baissé) ET assez de mots (au moins deux mots ou dix lettres) ; sinon le volume revient et la voix continue.
        floor_guard = bool(getattr(self.session, "floor_guard", False))
        if opened is None or now - opened > self.TRANSCRIPT_BARGE_IN_WINDOW_S:
            self._barge_user_text = ""
            return
        self._barge_user_text = (self._barge_user_text + text)[-200:]
        heard = self._letters(self._barge_user_text)
        if len(heard) < self.TRANSCRIPT_BARGE_IN_MIN_LETTERS:
            return
        if floor_guard and len(self._barge_user_text.split()) < 2 and len(heard) < self.FLOOR_GUARD_BARGE_IN_MIN_LETTERS:
            return
        if heard in self._letters(self._recent_assistant_text):
            # L'écho de JARVIS transcrit comme une entrée : surtout ne pas se couper soi-même.
            return
        self._trace(
            "voice.barge_in_transcript_confirmed",
            "Mots de l'utilisateur transcrits pendant que JARVIS parle : coupure",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "after_candidate_ms": round((now - opened) * 1000),
                  "floor_guard": floor_guard,
                  "letters": len(heard), "was_confirming": self._barge_confirming,
                  "decider": self.barge_in_decider, **self._near_end_levels()},
        )
        await self._barge_in()

    async def _on_barge_timeout(self, token: object) -> None:
        if not self._barge_pending or token != self._barge_pending_token or self._barge_confirming:
            return
        if self._owner_gated and self._owner_authority() and self._owner_state_value() not in (None, OwnerState.IDLE.value):
            # Solo Owner, garde au propriétaire (tâche 06) : le fournisseur
            # n'entend plus rien pendant que JARVIS parle, son silence ne
            # prouve donc pas l'écho. Le candidat du vérificateur est toujours
            # ouvert : parole soutenue, le verrou reste — comme après un
            # `speech_started` en tâche 05. Relâcher maintenant ferait monter
            # le couplage au niveau de cette voix, et rendrait le détecteur
            # sourd au propriétaire. Le verrou tombe quand le candidat se
            # ferme, sur une fenêtre qui ne contient plus que l'écho.
            asyncio.get_running_loop().call_later(self.barge_in_confirm_s, self._post, "barge_timeout", token)
            return
        self._barge_pending = False
        if self._barge_pending_ducked:
            self._set_output_gain(1.0)
        # Le fournisseur confirme parfois une vraie voix juste après la fenêtre
        # (mesuré le 17/09/2026 : 225 à 818 ms contre le vrai Realtime, et en
        # session 140 ms trop tard). Le premier rejet sur une même parole de
        # JARVIS n'apprend donc pas cette voix comme de l'écho ; un écho qui
        # rouvre la garde en boucle, lui, finit toujours par être appris.
        self._barge_rejections += 1
        self._barge_rejected_at = asyncio.get_running_loop().time()
        learn = self._barge_rejections > 1
        levels = self._near_end_levels()
        self._release_near_end(learn=learn)
        if self._barge_pending_ducked:
            self._trace(
                "voice.barge_in_rejected",
                "Parole locale non confirmée par le fournisseur : JARVIS reprend à plein volume",
                data={"conversation_id": self.conversation_id,
                      "session_id": str(getattr(self.session, "session_id", "")) or None,
                      "code": "barge_in_not_confirmed", "learned": learn,
                      "rejections": self._barge_rejections, **levels},
            )
        else:
            self._trace(
                "voice.barge_in_rejected",
                "Parole locale non confirmée par le fournisseur : garde d'écho refermée, volume jamais baissé",
                data={
                    "conversation_id": self.conversation_id,
                    "session_id": str(getattr(self.session, "session_id", "")) or None,
                    "code": "barge_in_not_confirmed",
                    "authority": self.barge_in_authority.value,
                    "learned": learn,
                    "rejections": self._barge_rejections,
                    **levels,
                },
            )

    #: Après un candidat refermé faute de confirmation, délai pendant lequel un
    #: `speech_started` du fournisseur vaut encore confirmation de ce candidat.
    BARGE_IN_LATE_CONFIRM_S = 0.6

    def _release_near_end(self, *, learn: bool) -> None:
        release = getattr(self.audio, "release_near_end", None)
        if release is None:
            return
        if learn:
            release()
            return
        try:
            release(learn=False)
        except TypeError:
            # Capture sans apprentissage réglable (piles de test) : la garde
            # se referme comme avant.
            release()

    def _late_barge_confirmation(self) -> bool:
        """Ce `speech_started` confirme-t-il le candidat qu'on vient de refermer ?

        La garde est fermée, mais le fournisseur a entendu ce qu'elle a laissé
        passer pendant la fenêtre : c'est la voix du candidat, pas l'écho.
        """

        rejected_at = self._barge_rejected_at
        if rejected_at is None or self.barge_in_authority is not BargeInAuthority.ACOUSTIC:
            return False
        return asyncio.get_running_loop().time() - rejected_at <= self.BARGE_IN_LATE_CONFIRM_S

    def _frame_counters(self) -> tuple[int, int] | None:
        """(trames intégrées, trames proches) de la capture, ou None."""

        counters = getattr(self.audio, "near_end_frame_counters", None)
        return counters if isinstance(counters, tuple) and len(counters) == 2 else None

    def _last_margin_db(self) -> float:
        """Dépassement de la dernière trame, ou 0 sans détecteur."""

        levels = self._near_end_levels()
        margin = levels.get("near_margin_db")
        return float(margin) if isinstance(margin, (int, float)) else 0.0

    async def _confirm_sustained_barge_in(self) -> None:
        """Le fournisseur confirme un candidat acoustique : baisser, puis mesurer.

        Le 17/09/2026, l'écho résiduel de JARVIS ouvrait un candidat, la garde
        laissait passer sa propre voix, et le VAD du fournisseur « confirmait »
        en moins d'une seconde : JARVIS se coupait lui-même (« Merci. »,
        transcript vide). La parade d'alors — attendre `barge_in_sustain_s` puis
        relire `_user_speaking` — n'en était pas une : `_user_speaking` est le
        verrou du VAD du fournisseur, et ce verrou reste fermé bien plus
        longtemps que la fenêtre. Le 18/09/2026, la trace le montre noir sur
        blanc : des coupures confirmées avec un micro à −79, −93, −103 dBFS,
        c'est-à-dire du silence, à 0,7 à 1,3 s du début de chaque phrase.

        La preuve est donc mesurée localement pendant la fenêtre, tous les
        `BARGE_IN_POLL_S` : combien de trames le détecteur juge « proches »
        (`barge_in_min_voiced_ms` exigées) et de combien la plus forte dépasse
        ses bornes (`barge_in_min_margin_db`). Un trou de silence de plus de
        `barge_in_silence_grace_s` referme le candidat **immédiatement**, et le
        volume revient sans attendre la fin de la fenêtre : une fin de phrase ne
        peut plus rester atténuée jusqu'à son terme.

        Sans capture duplex (piles de test, capture brute), le compteur n'existe
        pas et la décision reste celle d'avant : durée, puis `_user_speaking`.
        """

        if self._barge_confirming:
            return
        if self.barge_in_sustain_s <= 0:
            await self._barge_in()
            return
        loop = asyncio.get_running_loop()
        self._barge_confirming = True
        self._barge_counters = self._frame_counters()
        self._barge_frames_seen = 0
        self._barge_voiced_seen = 0
        self._barge_peak_margin_db = self._last_margin_db()
        self._barge_ducked_at = self._barge_voice_at = loop.time()
        if not self._barge_pending_ducked:
            self._set_output_gain(self.barge_in_duck_gain)
            self._barge_pending_ducked = True
        self._trace(
            "voice.barge_in_confirming",
            "Parole confirmée par le fournisseur : volume baissé, coupure si elle dure et porte",
            data={"conversation_id": self.conversation_id, "sustain_ms": round(self.barge_in_sustain_s * 1000),
                  "duck_gain": round(self.barge_in_duck_gain, 3),
                  "min_voiced_ms": round(self.barge_in_min_voiced_ms),
                  "min_margin_db": round(self.barge_in_min_margin_db, 1),
                  "local_evidence": self._barge_counters is not None,
                  "decider": self.barge_in_decider,
                  **self._near_end_levels()},
        )
        loop.call_later(min(BARGE_IN_POLL_S, self.barge_in_sustain_s), self._post, "barge_sustain", self._barge_pending_token)

    def _accumulate_barge_evidence(self, now: float) -> str | None:
        """Relever les compteurs de la capture et les verser dans la fenêtre.

        Rend le code de rejet quand le micro s'est tu assez longtemps pour
        refermer le candidat, `None` sinon. Extrait du pas de fenêtre pour que
        la décision prise sur une **fin de parole** voie la même preuve : sans
        ce relevé, une phrase terminée avant le premier pas paraîtrait n'avoir
        laissé aucune trace, et retomberait sur la voie « pas de preuve locale ».
        """

        counters = self._frame_counters()
        if counters is None or self._barge_counters is None:
            return None
        processed = max(0, counters[0] - self._barge_counters[0])
        voiced = max(0, counters[1] - self._barge_counters[1])
        self._barge_counters = counters
        self._barge_frames_seen += processed
        self._barge_voiced_seen += voiced
        if voiced:
            self._barge_voice_at = now
            self._barge_peak_margin_db = max(self._barge_peak_margin_db, self._last_margin_db())
            return None
        if not processed:
            # Aucune trame intégrée : la capture ne tourne pas (rejeu hors
            # ligne, périphérique arrêté). Son silence ne prouve rien —
            # surtout pas que l'utilisateur s'est tu.
            self._barge_voice_at = now
            return None
        if now - self._barge_voice_at >= self.barge_in_silence_grace_s:
            # Le micro s'est tu pendant que JARVIS jouait en sourdine : ce
            # n'était pas l'utilisateur. Le volume remonte tout de suite.
            return "barge_in_local_voice_gone"
        return None

    async def _on_barge_sustain(self, token: object) -> None:
        """Un pas de la fenêtre de preuve : accumuler, rejeter tôt, ou décider."""

        if not self._barge_confirming or token != self._barge_pending_token:
            return
        if not self._floor_live():
            # Plus rien à reprendre : la phrase s'est terminée pendant la preuve,
            # et le cerveau ne tient plus la main. Rendre le volume maintenant,
            # pas à la fin de la réponse. Une réflexion en cours, elle, garde la
            # fenêtre ouverte : il n'y a pas d'audio, mais il y a un tour.
            await self._reject_barge_confirmation("barge_in_output_finished")
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        rejection = self._accumulate_barge_evidence(now)
        if rejection is not None:
            if self._local_decides_barge_in() and self._barge_evidence_sufficient():
                # La voix s'est tue avant la fin de la fenêtre, mais la preuve
                # exigée à son terme est déjà là (10/12/2026 : 550 ms de voix,
                # 30 dB de marge, rejetée à 896 ms sur 900). Trancher, pas jeter.
                await self._decide_sustained_barge_in()
                return
            await self._reject_barge_confirmation(rejection)
            return
        if now - self._barge_ducked_at < self.barge_in_sustain_s:
            loop.call_later(BARGE_IN_POLL_S, self._post, "barge_sustain", self._barge_pending_token)
            return
        await self._decide_sustained_barge_in()

    def _barge_evidence_sufficient(self) -> bool:
        """La preuve locale accumulée suffit-elle déjà à la décision de fin de fenêtre ?"""

        if self._barge_counters is None or not self._barge_frames_seen:
            return False
        return (self._barge_voiced_seen * NEAR_END_FRAME_MS >= self.barge_in_min_voiced_ms
                and self._barge_peak_margin_db >= self.barge_in_min_margin_db)

    async def _decide_sustained_barge_in(self, *, require_provider_speech: bool = True) -> None:
        """Fin de la fenêtre : couper seulement sur une preuve locale tenue.

        `require_provider_speech` n'est levé que par `_settle_confirmation_on_speech_end()`,
        c'est-à-dire sur une fin de parole arrivée pendant la réflexion, alors
        que **rien ne joue**. Le verrou du VAD vient alors de retomber par
        définition : l'exiger encore reviendrait à rejeter toute phrase plus
        courte que la fenêtre. Ce n'est pas un relâchement de la protection
        anti-écho du 18/09 — celle-ci vit dans la preuve locale ci-dessous
        (millisecondes de voix proche, marge d'énergie), exigée à l'identique,
        et l'écho suppose un haut-parleur qui parle.
        """

        local = self._local_decides_barge_in()
        if require_provider_speech and not local and not self._user_speaking:
            await self._reject_barge_confirmation("barge_in_speech_too_short")
            return
        if self._barge_counters is None or not self._barge_frames_seen:
            if local:
                # Décision locale sans mesure locale : rien ne prouve que ce
                # n'est pas l'écho, et le fournisseur n'a pas voix au chapitre.
                await self._reject_barge_confirmation("barge_in_no_local_evidence")
                return
            # Aucune preuve locale disponible — pas de capture duplex, ou
            # capture arrêtée pendant la fenêtre : décision d'avant le
            # 18/09/2026, le VAD du fournisseur fait foi.
            await self._barge_in()
            return
        voiced_ms = self._barge_voiced_seen * NEAR_END_FRAME_MS
        if voiced_ms < self.barge_in_min_voiced_ms:
            await self._reject_barge_confirmation("barge_in_local_voice_too_short", voiced_ms=voiced_ms)
            return
        if self._barge_peak_margin_db < self.barge_in_min_margin_db:
            await self._reject_barge_confirmation("barge_in_local_voice_too_weak", voiced_ms=voiced_ms)
            return
        await self._barge_in()

    async def _settle_confirmation_on_speech_end(self) -> None:
        """La parole s'arrête pendant une fenêtre de preuve : jeter, ou trancher ?

        Pendant que JARVIS parle, une fin de parole précoce est le signe même de
        l'écho : bouffée brève, verrou qui retombe. Le candidat est jeté, et
        c'est la protection posée le 18/09/2026.

        Pendant la réflexion, rien ne sort du haut-parleur : il n'y a pas d'écho
        à confondre avec l'utilisateur, et jeter le candidat condamnerait toute
        phrase plus courte que `barge_in_sustain_s` — « stop », « attends » —
        c'est-à-dire précisément les phrases par lesquelles on reprend la main.
        On tranche alors sur la preuve locale déjà accumulée, sans en abaisser
        la barre.
        """

        if self._local_decides_barge_in():
            # Le VAD du fournisseur n'a pas voix au chapitre : la fenêtre de
            # preuve locale va à son terme et tranche seule.
            return
        if self._brain_floor() and not self._output_live():
            self._accumulate_barge_evidence(asyncio.get_running_loop().time())
            await self._decide_sustained_barge_in(require_provider_speech=False)
            return
        await self._reject_barge_confirmation("barge_in_speech_too_short")

    async def _reject_barge_confirmation(self, code: str, *, voiced_ms: float | None = None) -> None:
        """Preuve insuffisante : c'était l'écho, JARVIS reprend à plein volume.

        Le retour au volume normal est posé ici, avant la trace : quelle que
        soit la raison — silence local, parole trop courte, trop faible, ou
        sortie déjà terminée — la voix ne reste jamais baissée jusqu'à la fin
        de l'énoncé (retour du 18/09/2026).
        """

        self._barge_confirming = False
        self._barge_pending = False
        self._barge_pending_token += 1
        if self._barge_pending_ducked:
            self._set_output_gain(1.0)
        self._barge_pending_ducked = False
        levels = self._near_end_levels()
        ducked_ms = round(max(0.0, asyncio.get_running_loop().time() - self._barge_ducked_at) * 1000)
        seen_ms = self._barge_voiced_seen * NEAR_END_FRAME_MS if self._barge_counters is not None else 0
        # Apprendre, c'est décréter que ce qui vient d'être entendu était de
        # l'écho, et rendre le détecteur sourd à ce niveau. Légitime pour une
        # bouffée ; dangereux quand la capture a bel et bien entendu une voix
        # tenue — un locuteur qui reprend son souffle deviendrait inaudible.
        learn = seen_ms < self.barge_in_min_voiced_ms
        # S13 : une sortie qui vient de finir ne dit rien de l'écho (la voix a pu être celle de la personne, le 17/12/2026 à
        # +22 dB de marge) : rien n'est appris.
        if code == "barge_in_output_finished":
            learn = False
        self._barge_counters = None
        self._release_near_end(learn=learn)
        self._trace(
            "voice.barge_in_rejected",
            "Parole trop brève pour une interruption : JARVIS reprend à plein volume",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "code": code, "learned": learn, "ducked_ms": ducked_ms,
                  "voiced_ms": round(voiced_ms) if voiced_ms is not None else seen_ms,
                  "peak_margin_db": round(self._barge_peak_margin_db, 1),
                  **levels},
        )

    # -- Solo Owner : la confirmation du propriétaire coupe (tâche 05) --------

    #: Fenêtre de corrélation entre une coupure du propriétaire et le
    #: `speech_started` du fournisseur qui la précède ou la suit.
    OWNER_ADVISORY_WINDOW_S = 5.0

    def _owner_authority(self) -> bool:
        """La confirmation du propriétaire gouverne-t-elle le barge-in en ce moment ?

        Vrai seulement si l'autorité `OWNER` a été choisie à l'activation
        **et** que le vérificateur est abonné et prêt. Un vérificateur tombé
        en panne pendant la session ne peut plus reconnaître personne. Solo
        Owner se referme alors en sécurité (tâche 07, `_lose_owner`) : la
        garde reste au propriétaire, flux fermé — plus rien de ce que capte le
        micro n'atteint le fournisseur —, c'est tracé, et la session se
        désactive en disant pourquoi. Jamais de repli silencieux sur la salle
        ouverte.
        """

        if self.barge_in_authority is not BargeInAuthority.OWNER:
            return False
        availability: str | None = None
        ready = False
        if self._owner_attached:
            try:
                availability = VerifierAvailability(getattr(self._owner_source, "availability")).value
                ready = availability == VerifierAvailability.READY.value
            except Exception:
                ready = False
        if ready is not self._owner_ready:
            previous, self._owner_ready = self._owner_ready, ready
            if not ready:
                self._lose_owner("owner_verifier_unavailable", availability=availability)
            elif previous is not None:
                self._trace(
                    BARGE_IN_AUTHORITY_KIND,
                    "Vérificateur de locuteur de nouveau prêt : seul le propriétaire coupe JARVIS",
                    data={
                        "conversation_id": self.conversation_id,
                        "configured": BargeInAuthority.OWNER.value,
                        "authority": BargeInAuthority.OWNER.value,
                        "availability": availability,
                        "code": "owner_verifier_ready",
                    },
                )
        return ready

    #: Message du refus en cours de session (tâche 07) : ce qui s'est passé,
    #: ce qui est garanti, et comment en sortir.
    OWNER_LOST_MESSAGE = (
        "Mode Solo Owner suspendu : le vérificateur de locuteur ne répond plus. Par sécurité, plus rien "
        "de ce que capte le micro n'est transmis, et la session vocale se désactive. Réveillez Maestro "
        "pour réessayer ; si cela se répète, repassez conversation_mode sur open_room et relancez Voice."
    )

    def _lose_owner(self, code: str, *, availability: str | None = None, error: str | None = None) -> None:
        """Fermeture sûre de Solo Owner en cours de session (tâche 07).

        Synchrone, appelable de partout sur la boucle : l'entrée se referme
        tout de suite — garde au propriétaire, flux fermé —, puis la tâche
        principale désactive la session (`_on_owner_lost`).
        """

        if self._owner_lost:
            return
        self._owner_lost = True
        self._set_owner_gate(True)
        if self._owner_gated:
            self._close_owner_flow()
        data: dict[str, object] = {
            "conversation_id": self.conversation_id,
            "configured": BargeInAuthority.OWNER.value,
            "authority": BargeInAuthority.OWNER.value,
            "input": "closed",
            "availability": availability,
            "code": code,
        }
        if error is not None:
            data["error"] = error
        self._trace(
            BARGE_IN_AUTHORITY_KIND,
            "Vérificateur de locuteur indisponible : Solo Owner refermé par sécurité, plus rien n'atteint "
            "le fournisseur ; la session se désactive",
            level="warning",
            data=data,
        )
        self._post("owner_lost", data)

    async def _on_owner_lost(self, data: object) -> None:
        """Tâche principale : dire pourquoi, puis désactiver la session comme un « Jarvis mute »."""

        details = dict(data) if isinstance(data, dict) else {}
        code = str(details.get("code") or "owner_verifier_unavailable")
        message = self.OWNER_LOST_MESSAGE
        self._trace(
            AUTHORIZATION_REFUSED_KIND,
            message,
            level="warning",
            data={
                "conversation_id": self.conversation_id,
                "phase": "session",
                "conversation_mode": "solo_owner",
                "availability": details.get("availability"),
                "code": code,
            },
        )
        callback = self.on_authorization_refused
        if callback is not None:
            value = callback(code, message)
            if hasattr(value, "__await__"):
                await value
        await self._call(self.on_mute)

    def _attach_owner_source(self) -> Callable[[], None] | None:
        """S'abonner à l'état du propriétaire pour la durée de `_consume`.

        L'état courant sert de référence : ce qui a été publié avant ce bridge
        (session précédente, confirmation déjà ancienne) ne coupera rien.
        La garde de la capture est confiée au propriétaire d'emblée, flux
        fermé (tâche 07) : rien ne part avant qu'il ne soit reconnu.
        """

        source = self._owner_source
        if source is None:
            return None
        # Posé avant la garde : une capture qui la refuse ici doit refermer
        # l'entrée (`_set_owner_gate`), pas laisser Solo Owner se dégrader.
        self._owner_attached = True
        self._set_owner_gate(True)
        self._owner_loop = asyncio.get_running_loop()
        try:
            baseline = source.owner_state
            self._owner_session, self._owner_sequence = int(baseline.session), int(baseline.sequence)
            detach = source.add_owner_listener(self._owner_listener)
        except Exception as exc:
            self._owner_attached = False
            self._owner_loop = None
            self._owner_ready = False
            self._lose_owner("owner_listener_unavailable", error=type(exc).__name__)
            return None
        # État initial de l'autorité : rien à dire s'il est prêt.
        self._owner_authority()
        return detach

    def _detach_owner_source(self, detach: Callable[[], None] | None) -> None:
        self._owner_attached = False
        self._owner_loop = None
        if self._owner_gated:
            # La garde reste au propriétaire jusqu'à la remise à zéro de la
            # capture : rendre la main à la règle acoustique maintenant
            # laisserait passer le micro brut le temps que la session se
            # referme (tâche 07).
            self._close_owner_flow()
        if detach is None:
            return
        try:
            detach()
        except Exception:
            # Désabonnement best effort : la session vocale se ferme de toute façon.
            pass

    def _owner_listener(self, snapshot: OwnerStateSnapshot) -> None:
        """Rappel du fil du vérificateur : passer la main à la boucle, rien d'autre.

        Jamais d'exception ici — le publieur retirerait l'abonnement — et
        jamais d'appel en retour vers le vérificateur.
        """

        loop = self._owner_loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._post, "owner_state", snapshot)
        except RuntimeError:
            # La boucle se ferme : plus personne à prévenir.
            pass

    async def _on_owner_state(self, snapshot: object) -> None:
        """Nouvel état du propriétaire, sur la tâche principale (D05, D09).

        Le déclencheur Solo Owner : le propriétaire confirmé pendant que JARVIS
        est audible (`far_end`) et qu'une sortie non encore coupée joue ou
        attend. L'arrêt local part aussitôt, sans attendre le fournisseur ;
        annulation et troncature suivent en best effort (`_barge_in`).

        Écartés : un état périmé (séquence déjà vue) ou d'une session
        antérieure de la capture, une confirmation pendant que JARVIS se tait —
        il n'y a rien à couper, et ce n'est pas à ce bridge d'ouvrir un tour
        (tâche 07) —, et une confirmation qui suit une coupure déjà faite.

        Flux vers le fournisseur (tâche 06, garde au propriétaire) : toute
        confirmation ouvre le flux — après l'arrêt local et l'envoi de
        l'annulation et de la troncature s'il y a eu coupure, pour que
        l'historique du fournisseur soit aligné avant la parole qui suit. La
        capture rejoue alors, une fois, le préfixe jamais envoyé depuis
        `owner_onset_ms`, puis le direct. Un verdict « étranger » ou la fin du
        candidat referment le flux : que JARVIS parle ou se taise (tâche 07),
        le fournisseur n'entend plus que du silence. Une réponse brève
        reconnue à la fin de son candidat arrive en `owner_confirmed` puis
        `idle` : la capture rejoue tout le candidat, puis referme.

        Un état qui arrive alors que le vérificateur n'est plus prêt referme
        Solo Owner (`_owner_authority`), sans rien ouvrir.
        """

        if not isinstance(snapshot, OwnerStateSnapshot):
            return
        if snapshot.session < self._owner_session or snapshot.sequence <= self._owner_sequence:
            return
        self._owner_session, self._owner_sequence = snapshot.session, snapshot.sequence
        if not self.continuous or not self._owner_authority():
            return
        await self._hold_for_candidate(snapshot.state)
        if snapshot.state is OwnerState.OWNER_CONFIRMED:
            cut = snapshot.far_end and self._interruptible_output()
            if cut:
                await self._barge_in(owner=snapshot)
            self._open_owner_flow(snapshot, cut=cut)
        elif snapshot.state in (OwnerState.IDLE, OwnerState.REJECTED) and self._owner_gated:
            self._close_owner_flow()

    async def _hold_for_candidate(self, state: OwnerState) -> None:
        """Solo Owner : l'ordonnanceur ne lance rien par-dessus une voix pas encore jugée (D14).

        Un candidat acoustique encore sans verdict peut être le propriétaire,
        pas encore reconnu (≈ 1,5 à 2 s) : un accusé ou une réponse lancés
        maintenant lui parleraient par-dessus. Il tient donc l'ordonnanceur
        (`on_user_speech`), comme le VAD du fournisseur en salle ouverte ; le
        propriétaire reconnu aussi. Un verdict « étranger » ou la fin du
        candidat le libèrent : une autre voix ne retient JARVIS que le temps
        d'être jugée, jamais indéfiniment — et ne crée ni accusé ni tour. Elle
        peut en revanche faire tomber un accusé en attente, comme toute prise
        de parole (l'accusé est facultatif, parler sur le propriétaire ne l'est
        pas).
        """

        speaking = state in (OwnerState.CANDIDATE, OwnerState.OWNER_CONFIRMED)
        if speaking is self._local_speech:
            return
        self._local_speech = speaking
        await self._notify_user_speech()

    #: Après la fermeture du flux du propriétaire, délai pendant lequel un
    #: nouveau segment du VAD fournisseur lui est encore attribué : le rejeu
    #: part d'un bloc, le fournisseur le segmente avec retard, et une réponse
    #: brève est rejouée et refermée d'un seul geste.
    OWNER_SEGMENT_GRACE_S = 3.0
    #: Traces `voice.input.non_owner_dropped` du bridge par minute, au plus.
    MAX_DROP_TRACES_PER_MINUTE = 30

    def _input_gated(self) -> bool:
        """Solo Owner avec garde au propriétaire : seul le flux qu'il ouvre atteint le fournisseur."""

        return self.continuous and self.barge_in_authority is BargeInAuthority.OWNER and self._owner_gated

    def _admit_provider_segment(self, item_id: str | None) -> bool:
        """Un `speech_started` du fournisseur vient-il du flux du propriétaire ?

        Défense en profondeur (tâche 07) : la capture ne transmet déjà rien
        d'autre, le fournisseur ne devrait donc rien segmenter d'autre. Ce
        qui commence hors du flux ouvert — et de son court délai — est écarté
        et tracé ; la décision est retenue pour le transcript du segment.
        """

        at = self._owner_forwarded_at
        admitted = self._owner_flow_open or (at is not None and self._clock() - at <= self.OWNER_SEGMENT_GRACE_S)
        self._last_segment_owner = admitted
        if item_id:
            self._segment_owner[item_id] = admitted
            while len(self._segment_owner) > 16:
                self._segment_owner.pop(next(iter(self._segment_owner)))
        if not admitted:
            self._drop_input("provider_speech_unverified")
        return admitted

    def _segment_from_owner(self, item_id: str | None) -> bool:
        if item_id and item_id in self._segment_owner:
            return self._segment_owner.pop(item_id)
        return self._last_segment_owner

    def _drop_input(self, reason: str) -> None:
        """Tracer une entrée écartée côté fournisseur : raison seule, jamais le texte ni l'audio."""

        now = self._clock()
        sent = self._drop_traces
        while sent and now - sent[0] >= 60.0:
            sent.popleft()
        if len(sent) >= self.MAX_DROP_TRACES_PER_MINUTE:
            self._drops_suppressed += 1
            return
        sent.append(now)
        data: dict[str, object] = {
            "conversation_id": self.conversation_id,
            "mode": "enforce",
            "source": "provider",
            "reason": reason,
            "code": f"input_{reason}",
        }
        if self._drops_suppressed:
            data["suppressed"] = self._drops_suppressed
            self._drops_suppressed = 0
        self._trace(
            INPUT_NON_OWNER_DROPPED_KIND,
            "Entrée écartée : ce segment ne vient pas du flux ouvert par le propriétaire",
            data=data,
        )

    def _close_owner_flow(self) -> None:
        """Refermer le flux du propriétaire vers le fournisseur (silence à la place du micro)."""

        if self._owner_flow_open:
            self._owner_flow_open = False
            self._owner_forwarded_at = self._clock()
        close = getattr(self.audio, "close_owner_flow", None)
        if close is not None:
            close()

    def _set_owner_gate(self, enabled: bool) -> None:
        """Confier (ou reprendre) la garde de la capture au propriétaire ; retenir si elle l'a acceptée."""

        setter = getattr(self.audio, "set_owner_gate", None)
        accepted = False
        if setter is not None:
            try:
                accepted = bool(setter(enabled))
            except Exception:
                accepted = False
        self._owner_gated = enabled and accepted
        if (
            enabled
            and not accepted
            and self._owner_attached
            and self.barge_in_authority is BargeInAuthority.OWNER
            and getattr(self.audio, "owner_gate_supported", False)
        ):
            # Spec §3 : jamais de repli silencieux. Sans la garde, Solo Owner
            # deviendrait « le propriétaire coupe, mais tout le monde est
            # transmis » ; on referme plutôt l'entrée, comme pour un
            # vérificateur perdu. L'activation refuse déjà une capture sans
            # tampon de rejeu (`solo_owner_capture_unsupported`) : ce cas-ci est
            # celui d'une capture duplex qui se dérobe à l'ouverture de la
            # session.
            self._lose_owner("solo_owner_capture_unsupported")

    def _open_owner_flow(self, snapshot: OwnerStateSnapshot, *, cut: bool) -> None:
        """Demander à la capture le rejeu du préfixe du propriétaire, puis le direct."""

        if not self._owner_gated or snapshot.owner_onset_ms is None:
            return
        self._owner_replay_context = {
            "session": snapshot.session,
            "sequence": snapshot.sequence,
            "candidate_onset_ms": snapshot.candidate_onset_ms,
            "owner_onset_ms": snapshot.owner_onset_ms,
            "confirmed_ms": snapshot.confirmed_ms,
            "stop_stream_ms": self._owner_stop_stream_ms if cut else None,
            "barge_in": cut,
        }
        self._owner_flow_open = True
        self._owner_forwarded_at = self._clock()
        self.audio.open_owner_flow(  # type: ignore[attr-defined]
            snapshot.owner_onset_ms, candidate_onset_ms=snapshot.candidate_onset_ms
        )

    def _on_owner_replay(self) -> None:
        """La capture a rejoué un préfixe du propriétaire : le dater (`voice.owner.replay`).

        Scalaires seulement, horloge de la capture : début estimé, confirmation,
        arrêt local, début et durée du rejeu, et ce qui n'a pas été rejoué —
        déjà envoyé, ou plus ancien que le tampon (`clamped_ms`, avertissement).
        Un rejeu vide hors coupure (tout était déjà parti) n'est pas tracé.
        Depuis la tâche 07, JARVIS silencieux, le fournisseur n'a rien reçu
        avant la confirmation : chaque tour du propriétaire a son rejeu.
        """

        take = getattr(self.audio, "take_owner_replays", None)
        if take is None:
            return
        context, self._owner_replay_context = self._owner_replay_context, None
        for replay in take():
            replay_ms = int(getattr(replay, "replay_ms", 0))
            clamped_ms = int(getattr(replay, "clamped_ms", 0))
            onset = getattr(replay, "owner_onset_ms", None)
            until = getattr(replay, "until_ms", None)
            matched = context if context is not None and context.get("owner_onset_ms") == onset else {}
            self._last_replay_ms = replay_ms
            if not (replay_ms or clamped_ms or matched.get("barge_in")):
                continue
            confirmed = matched.get("confirmed_ms")
            data: dict[str, object] = {
                "conversation_id": self.conversation_id,
                "session": matched.get("session"),
                "sequence": matched.get("sequence"),
                "candidate_onset_ms": matched.get("candidate_onset_ms"),
                "owner_onset_ms": onset,
                "confirmed_ms": confirmed,
                "stop_stream_ms": matched.get("stop_stream_ms"),
                "barge_in": bool(matched.get("barge_in")),
                "requested_from_ms": getattr(replay, "requested_from_ms", None),
                "replay_from_ms": getattr(replay, "from_ms", None),
                "replay_until_ms": until,
                "replay_ms": replay_ms,
                "margin_ms": getattr(replay, "margin_ms", None),
                "already_sent_ms": getattr(replay, "already_sent_ms", None),
                "clamped_ms": clamped_ms,
                "buffer_ms": getattr(replay, "buffer_ms", None),
                "confirm_to_replay_ms": until - confirmed
                if isinstance(until, int) and isinstance(confirmed, int) and until >= confirmed
                else None,
            }
            if clamped_ms:
                data["code"] = "owner_replay_clamped"
            self._trace(
                OWNER_REPLAY_KIND,
                "Début de phrase du propriétaire plus ancien que le tampon : rejeu tronqué"
                if clamped_ms
                else "Début de phrase du propriétaire rejoué vers le fournisseur, puis le direct",
                level="warning" if clamped_ms else "info",
                data=data,
            )

    def _on_owner_replay_dropped(self) -> None:
        """La file d'envoi a perdu un rejeu : le dire, jamais un succès muet (spec §3)."""

        self._trace(
            OWNER_REPLAY_KIND,
            "Rejeu du propriétaire perdu : la file d'envoi au fournisseur était saturée, ce début de "
            "phrase ne lui parviendra pas",
            level="warning",
            data={
                "conversation_id": self.conversation_id,
                "code": "owner_replay_dropped",
                "dropped_replays": int(getattr(self.audio, "dropped_replays", 0)),
            },
        )

    def _interruptible_output(self) -> bool:
        """Reste-t-il une sortie audible, ou reçue et à venir, qui n'a pas été coupée ?

        `_output_live()` reste vrai après une coupure tant que la lecture n'a
        pas jeté les blocs reçus avant elle : sur ce seul critère, un second
        signal couperait deux fois. Ici, seul compte ce qui n'est ni sous la
        marque de coupure ni sur la liste noire des sorties interrompues.
        """

        if self._playing:
            return True
        if self._queued_audio <= 0 or self._seq <= self._drop_audio_before:
            return False
        if not self._received_outputs:
            # Pile sans identifiant de sortie : l'audio reçu après la marque
            # de coupure ne peut appartenir qu'à une sortie nouvelle.
            return True
        return any(identity not in self._interrupted_outputs for identity in self._received_outputs)

    def _note_owner_candidate(self) -> None:
        """Solo Owner : la parole proche n'est qu'un candidat acoustique (D03, D04).

        Ni baisse de volume ni coupure : une conversation de bureau continue
        ferait sinon onduler la voix de JARVIS, et une autre voix n'a pas le
        droit de l'interrompre. Seule la confirmation du propriétaire coupe
        (`_on_owner_state`).

        Le délai de confirmation acoustique reste celui de la salle ouverte :
        sans `speech_started` du fournisseur dans `barge_in_confirm_s`, la
        garde se referme et le détecteur apprend l'écho (`release_near_end`).
        Avec lui, c'est bien de la parole : la garde reste ouverte, pour que le
        fournisseur entende la phrase depuis son début si c'est le propriétaire.

        Garde au propriétaire (tâche 06, capture avec tampon de rejeu) : le
        verrou n'ouvre plus rien, le fournisseur n'entend pas cette voix. Le
        délai ne relâche le verrou qu'une fois le candidat du vérificateur
        refermé (`_on_barge_timeout`) ; le début de phrase du propriétaire
        part au rejeu (`_open_owner_flow`).
        """

        if self._user_speaking or self._barge_pending:
            return
        self._barge_pending = True
        self._barge_pending_ducked = False
        self._barge_pending_token += 1
        token = self._barge_pending_token
        self._trace(
            "voice.barge_in_pending",
            "Parole détectée localement pendant que JARVIS parle : identité en vérification, volume inchangé",
            data={"conversation_id": self.conversation_id, "authority": BargeInAuthority.OWNER.value},
        )
        asyncio.get_running_loop().call_later(self.barge_in_confirm_s, self._post, "barge_timeout", token)

    def _owner_state_value(self) -> str | None:
        try:
            return OwnerState(self._owner_source.owner_state.state).value  # type: ignore[union-attr]
        except Exception:
            return None

    def _note_provider_speech(self, *, jarvis_audible: bool) -> None:
        """Solo Owner : le `speech_started` du fournisseur corrèle, il ne coupe jamais (D09).

        Le VAD du fournisseur entend toute voix que la garde laisse passer —
        une autre personne aussi bien que le propriétaire en cours de
        vérification. Il ne décide donc rien, qu'il arrive avant, après ou
        jamais :

        - JARVIS audible, aucun propriétaire confirmé : JARVIS continue. Le
          signal vaut confirmation acoustique (de la parole, pas de l'écho) :
          le délai de `_note_owner_candidate` ne refermera pas la garde. Il est
          retenu pour dater l'avance du fournisseur si le propriétaire est
          confirmé ensuite ;
        - juste après une coupure du propriétaire : le fournisseur rattrape la
          décision locale ; son retard est mesuré, rien n'est recoupé.

        La trace `voice.barge_in.provider_advisory` ne porte que des scalaires.
        """

        now = self._clock()
        data: dict[str, object] = {
            "conversation_id": self.conversation_id,
            "session_id": str(getattr(self.session, "session_id", "")) or None,
            "owner_state": self._owner_state_value(),
            "guard_open": bool(getattr(self.audio, "echo_guard_open", True)),
        }
        if jarvis_audible and self._interruptible_output():
            self._provider_speech_at = now
            if self._barge_pending:
                self._barge_pending = False
                self._barge_pending_token += 1
            data["relation"] = "awaiting_owner"
            message = "Début de parole signalé par le fournisseur, aucun propriétaire confirmé : JARVIS continue"
        else:
            stopped = self._owner_stopped_at
            if stopped is None or now - stopped > self.OWNER_ADVISORY_WINDOW_S:
                return
            self._owner_stopped_at = None
            data["relation"] = "after_owner_stop"
            data["lag_ms"] = round((now - stopped) * 1000)
            # Garde au propriétaire : le fournisseur n'a pu entendre que le
            # rejeu, ce début de parole le segmente (tâche 06).
            data["replay_ms"] = self._last_replay_ms
            message = "Début de parole signalé par le fournisseur après l'arrêt local : corrélé, rien à recouper"
        self._trace(BARGE_IN_PROVIDER_ADVISORY_KIND, message, data=data)

    #: Combien de temps la seule voix captée peut prolonger une conversation
    #: sans le moindre échange (tour adressé, parole de JARVIS, réveil) : une
    #: longue explication tient, une conversation voisine finit par rendre la
    #: main (Décision 10 : le bavardage de la pièce ne garde pas la séance).
    VOICE_ENGAGEMENT_MAX_S = 180.0

    def _engaged(self) -> bool:
        """L'utilisateur est-il en conversation avec JARVIS en ce moment ?

        La fenêtre court depuis le dernier échange réel, ou depuis la dernière
        voix captée pendant la conversation : parler à JARVIS, c'est être en
        conversation avec lui (retour utilisateur du 4 décembre 2026).
        """

        if self.engagement_window_s <= 0:
            return True
        if self.continuous and self._output_live():
            # JARVIS / Maestro parle : le minuteur est suspendu, et la fin de
            # sa parole le remet à zéro (`realtime.response_done`). Une réponse
            # arrivée après un long calcul rend donc l'écoute active, au lieu
            # de laisser la personne redire « Maestro » (cartes du 7 décembre
            # 2026). Ce qui est capté pendant ce temps passe toujours les
            # filtres d'écho et de bruit avant tout adressage.
            return True
        now = self._clock()
        if now - self._last_engaged <= self.engagement_window_s:
            return True
        voice = self._voice_engaged_at
        return voice is not None and voice >= self._last_engaged and now - voice <= self.engagement_window_s

    def _measure_segment_voice_ms(self) -> float | None:
        """Millisecondes de voix locale du segment qui se clôt, ou None (pas de capture duplex : pas de mesure).

        Zéro sans voix confirmée (`user_voice`) pendant le segment ; sinon les
        trames proches comptées par le détecteur depuis le segment précédent,
        ou, sans compteurs, la durée confirmée estimée. Solo Owner : None (le
        segment a déjà passé la porte du propriétaire, `_segment_from_owner`).
        """

        if not getattr(self.audio, "has_echo_guard", False) or self.barge_in_authority is BargeInAuthority.OWNER:
            return None
        span = self._segment_local_voice
        if span is None:
            return 0.0
        counters, before = self._frame_counters(), self._segment_counters
        if counters is not None and before is not None:
            return float(max(0, counters[1] - before[1]) * NEAR_END_FRAME_MS)
        return round((span[1] - span[0]) * 1000.0 + SoundDeviceRealtimeAudio.USER_VOICE_MIN_FRAMES * NEAR_END_FRAME_MS, 1)

    def _short_turn_near_playback(self, near_playback: bool) -> bool:
        """Pendant la parole de JARVIS, ou moins de `SHORT_TURN_PLAYBACK_WINDOW_S` après (segments courts)."""

        return (near_playback or self._output_live()
                or self._clock() - self._last_playback_end < SHORT_TURN_PLAYBACK_WINDOW_S)

    def _record_turn_evidence(self, *, correlation_id: str | None, text: str, addressing: str) -> None:
        """Trace `voice.turn_evidence` et WAV local d'un tour que Core vient d'accepter (`voice_evidence`)."""

        evidence, self._turn_evidence = self._turn_evidence, None
        if evidence is None:
            return
        wav = None
        store = self.evidence_store
        recent = getattr(self.audio, "recent_input", None)
        bounds = evidence.pop("_mono", None)
        if store is not None and callable(recent) and isinstance(bounds, tuple):
            start, stop = bounds
            try:
                path = store.write(recent(start - 0.6, None if stop is None else stop + 0.3),
                                   correlation_id=correlation_id)
            except Exception:  # noqa: BLE001 - la preuve ne coûte jamais le tour
                path = None
            wav = path.name if path is not None else None
        self._trace("voice.turn_evidence", "Tour vocal envoyé au cerveau : preuves de la voix", data={
            "conversation_id": self.conversation_id, "correlation_id": correlation_id,
            "text": text[:300], "addressing": addressing, "wav": wav, **evidence})

    def _transcript_barge_in_evidence(self, text: str, *, near_playback: bool) -> str | None:
        """Ce transcript doit-il couper la parole en cours ? La preuve (`address_name`, `local_voice`), ou None.

        Appelé après les filtres de bruit et d'écho (`noise_reason`,
        `EchoGuard`) : ce qui arrive ici n'est déjà ni une formule
        d'hallucination ni une phrase que JARVIS est en train de dire. Il faut
        en plus, pour couper :

        - que JARVIS parle encore ici (rien à couper sinon) et que le segment
          ait commencé pendant sa parole ou juste après (`near_playback`) ;
        - la salle ouverte (`ACOUSTIC`) sur la voie cerveau : Solo Owner garde
          son autorité propre, la conversation directe la sienne ;
        - une preuve que c'est une personne : le nom de l'assistant prononcé
          (« Maestro, attends »), ou une voix confirmée par la capture locale
          pendant ce segment (`user_voice` : voix proche soutenue au-dessus de
          l'écho prédit). Sans capture duplex il n'y a pas de cette preuve-là,
          et la coupure acoustique d'avant (`speech_started`) fait foi seule.
        """

        if (not self.continuous or self.direct_conversation or not near_playback or not text
                or self.barge_in_authority is not BargeInAuthority.ACOUSTIC or not self._output_live()):
            return None
        if mentions_address_name(text):
            return "address_name"
        if getattr(self.audio, "has_echo_guard", False) and self._closing_segment_local_voice is not None:
            return "local_voice"
        return None

    @property
    def engaged(self) -> bool:
        """La personne est écoutée sans redire le nom de l'assistant (lu par le runtime pour l'orbe)."""

        return self._engaged()

    @property
    def output_live(self) -> bool:
        """JARVIS parle ici (lecture en cours ou audio reçu pas encore joué) : le minuteur de veille est suspendu."""

        return self._output_live()

    @property
    def user_voice_holds_session(self) -> bool:
        """L'utilisateur parle, en conversation, et sa phrase n'est pas encore jugée.

        Le runtime ne ferme pas la séance sous lui (délai d'inactivité). Une
        fois la phrase transcrite, c'est son adressage qui décide : une phrase
        de la pièce ne réarme rien (Décision 10), une phrase adressée réarme
        par son propre chemin.
        """

        if self.barge_in_authority is BargeInAuthority.OWNER and not self._local_speech:
            # Solo Owner : seule la voix du propriétaire compte, jamais celle d'un collègue.
            return False
        return self._user_voice and self._voice_segment_open and (self._engaged() if self.continuous else True)

    async def _rest_surface(self) -> None:
        """L'état d'écran entre deux segments qui n'étaient pas pour JARVIS.

        Le micro reste ouvert — la session continue d'entendre, et un vrai
        réveil (touche, « Jarvis… ») passe toujours. Ce qui change est ce que
        l'utilisateur voit : hors conversation engagée, une phrase captée à
        côté ne doit pas allumer l'écoute, sans quoi JARVIS a l'air de se
        déclencher pour lui à chaque fois qu'on parle dans la pièce. Engagé
        (réveil récent, réponse de JARVIS, demande adressée il y a peu), on
        revient à l'écoute comme avant : l'utilisateur est en train de lui
        parler, et cacher l'écoute lui ferait croire qu'il n'est plus entendu.
        """

        if self.continuous and self.on_idle is not None and not self._engaged():
            await self._call(self.on_idle)
            return
        await self._call(self.on_listening)

    def _segment_was_near_playback(self, item_id: str | None) -> bool:
        if item_id and item_id in self._segment_near_playback:
            return self._segment_near_playback.pop(item_id)
        return self._last_segment_near_playback

    #: Après la fin d'une parole de JARVIS, un segment peut encore contenir son
    #: écho (réverbération, tampon du périphérique).
    ECHO_WINDOW_S = 2.0

    #: Une erreur du fournisseur reçue dans ce délai après une annulation ou
    #: une troncature est la réponse à cette commande, pas une panne.
    CONTROL_ERROR_WINDOW_S = 5.0

    async def _note_user_speech(self, active: bool) -> None:
        """Le VAD du fournisseur entend l'utilisateur, ou ne l'entend plus."""

        if self._user_speaking == active:
            return
        self._user_speaking = active
        await self._notify_user_speech()

    async def _notify_user_speech(self) -> None:
        """Prévenir l'ordonnanceur : VAD du fournisseur, ou candidat local en Solo Owner.

        En salle ouverte seul le VAD du fournisseur compte, exactement comme
        avant ; `_user_speaking` reste le sien (le barge-in le lit).
        """

        speaking = self._user_speaking or self._local_speech
        if self._user_voice_confirmed():
            await self._note_user_voice()
        if speaking == self._notified_speech:
            return
        self._notified_speech = speaking
        await self._call_with(self.on_user_speech, speaking)

    #: Silence après lequel la voix de l'utilisateur n'est plus affichée. Plus
    #: long qu'un blanc entre deux mots, pour que l'orbe ne clignote pas.
    USER_VOICE_RELEASE_S = 0.8

    def _user_voice_confirmed(self) -> bool:
        """VAD du fournisseur, ou propriétaire reconnu — jamais un candidat encore à juger."""

        if self._user_speaking:
            return True
        return self._local_speech and self._owner_state_value() == OwnerState.OWNER_CONFIRMED.value

    async def _note_user_voice(self, *, local: bool = False) -> None:
        """La voix de l'utilisateur est captée : l'orbe passe au vert, aussitôt.

        `local` : la preuve vient de la capture duplex (voix proche soutenue,
        au-dessus de l'écho prédit), pas du VAD ou de la transcription du
        fournisseur. Elle seule date la voix du segment en cours.
        """

        self._user_voice_at = self._clock()
        self._voice_segment_open = True
        if local:
            first = self._segment_local_voice[0] if self._segment_local_voice is not None else self._user_voice_at
            self._segment_local_voice = (first, self._user_voice_at)
        # Phrases fantômes (7 décembre 2026) : seule une vraie voix prolonge la
        # conversation — confirmée par la capture locale (ou le propriétaire
        # en Solo Owner) ; le VAD ou la transcription du fournisseur seuls
        # répondent aussi au bruit et à l'écho. Sans capture duplex, pas de
        # preuve locale possible : le fournisseur fait foi, comme avant.
        real_voice = (local or not getattr(self.audio, "has_echo_guard", False)
                      or (self.barge_in_authority is BargeInAuthority.OWNER and self._local_speech))
        if (real_voice and self._engaged()
                and self._user_voice_at - self._last_engaged <= self.VOICE_ENGAGEMENT_MAX_S):
            # Parler à JARVIS, c'est être en conversation avec lui : la fenêtre
            # d'engagement court depuis le dernier mot, pas depuis le dernier
            # tour adressé. Sans ce réarmement, une explication de plus de
            # `engagement_window_s` finissait hors fenêtre, était classée
            # « incertaine » et n'arrivait jamais au cerveau (le PA de Symphonia
            # écarte le doute) ; chaque relance suivante subissait le même sort,
            # l'orbe restait au bleu, et seul un réveil rendait la parole
            # (retour utilisateur du 4 décembre 2026, 14 phrases perdues en une
            # semaine). Hors fenêtre, la voix ne réengage pas : une conversation
            # voisine ne doit pas ouvrir la porte d'elle-même ; et la voix seule
            # ne prolonge pas au-delà de `VOICE_ENGAGEMENT_MAX_S`.
            self._voice_engaged_at = self._user_voice_at
        if not self._user_voice_check:
            self._user_voice_check = True
            asyncio.get_running_loop().call_later(self.USER_VOICE_RELEASE_S, self._post, "user_voice_check")
        if self._user_voice:
            return
        self._user_voice = True
        await self._call_with(self.on_user_voice, True)

    async def _check_user_voice(self) -> None:
        self._user_voice_check = False
        if not self._user_voice:
            return
        quiet = self._clock() - self._user_voice_at
        if quiet < self.USER_VOICE_RELEASE_S or self._user_voice_confirmed():
            self._user_voice_check = True
            # Silence local déjà passé mais VAD encore vrai : relire au même
            # rythme que le relâchement, pas 20 fois par seconde.
            remaining = self.USER_VOICE_RELEASE_S - quiet
            delay = max(0.05, remaining) if remaining > 0 else self.USER_VOICE_RELEASE_S
            asyncio.get_running_loop().call_later(delay, self._post, "user_voice_check")
            return
        self._user_voice = False
        await self._call_with(self.on_user_voice, False)

    async def _note_addressed_turn(
        self, text: str, correlation_id: str | None, *, opened: tuple[object, object] | None = None,
        context_projected: bool = False,
    ) -> None:
        """Remettre le tour adressé à la politique de manifestation.

        Appelé pour **chaque** tour adressé du mode continu, sur les deux
        voies : celle du cerveau (`_submit_brain_turn`) et la voie directe des
        architectures typées, où la surface répond elle-même. Les deux portent
        une identité de tour différente — `_last_correlation_id` d'un côté,
        `accepted.source.correlation_id` de l'autre — d'où le paramètre
        explicite plutôt qu'une lecture d'attribut : la première version lisait
        `_last_correlation_id`, qui reste `None` sur la voie directe, et le
        contrat y était donc inerte.

        Quel que soit le mode d'interaction : c'est le destinataire qui décide
        s'il en fait quelque chose. Distinct de `_request_reflex`, dont la porte
        de sortie s'éteint avec le préambule (`reflex_delay_s = 0`) alors que la
        politique de manifestation, elle, doit rester câblée.

        Aucun garde ici : le destinataire
        (`SpeechScheduler.note_addressed_turn`) est total par construction, et
        un `try` que rien ne peut déclencher est un garde qu'aucun test
        n'atteint.

        `opened` (Slice 04, P3) : `(service, plan)` quand le bridge a **déjà**
        ouvert le tour, avant de le soumettre. Ils sont transmis tels quels — le
        plan peut être `None`, autorisé sans plan — et le destinataire ne
        rouvre pas. Absent : le destinataire ouvre lui-même, comme avant.

        `context_projected` (Slice 05, P4) : la projection du plan est **partie
        avec le tour** que Core a accepté. C'est ce que la ligne
        `addressed_brain_turn` affirme ensuite ; la voie directe ne le dit
        jamais, faute de tour cerveau.
        """

        if self.on_addressed_turn is None or correlation_id is None:
            return
        if opened is None:
            value = self.on_addressed_turn(text, correlation_id=correlation_id)
        else:
            turns, plan = opened
            value = self.on_addressed_turn(text, correlation_id=correlation_id, plan=plan, turns=turns,
                                           context_projected=context_projected)
        if hasattr(value, "__await__"):
            await value

    async def _request_reflex(self, text: str) -> None:
        """Proposer un accusé de réception à l'ordonnanceur, qui décidera s'il sert.

        Il ne partira que si le cerveau tarde : une réponse rapide rend
        l'accusé inutile, et l'ordonnanceur le jette alors.
        """

        if self.on_reflex is None or self._last_correlation_id is None:
            return
        value = self.on_reflex(text, correlation_id=self._last_correlation_id, avoid=tuple(self._recent_reflexes))
        if hasattr(value, "__await__"):
            await value

    # -- traitement d'un évènement -------------------------------------------

    async def _handle_event(self, event: ProtocolEnvelope) -> bool:
        """Traiter un évènement ; rend True quand la session doit s'arrêter."""

        if event.message_type == "realtime.audio_done":
            if self.on_response_done is None:
                await self._call(self.on_listening)
        elif event.message_type == "realtime.output_started":
            if getattr(self.session, "playback_suppressed", False):
                return False
            # JARVIS commence à parler : de la parole utile, donc du
            # temps rendu à l'utilisateur pour répondre (Décision 10).
            self._track_playback_output(event)
            if _optional_text((event.payload or {}).get("speech_id")) is not None:
                # Une sortie portant une demande de parole est celle du
                # cerveau : il vient de rendre sa réponse, il ne réfléchit
                # plus. Une sortie sans `speech_id` est un réflexe de surface,
                # et ne dit rien de l'état du cerveau.
                await self._note_brain_pending(False)
            await self._notify_output(event)
            self._trace(
                "voice.output_started",
                "Sortie vocale ouverte",
                data={
                    "conversation_id": self.conversation_id,
                    "output_id": event.payload.get("output_id"),
                    "speech_id": event.payload.get("speech_id"),
                },
            )
            await self._call(self.on_addressed)
        elif event.message_type == "realtime.transcript_delta":
            # Transcription partielle de l'entrée : une observation
            # révisable, pas un tour adressé (Décisions 07 et 10). Elle
            # ne réarme pas le délai, et elle n'est pas journalisée :
            # elle arrive plusieurs fois par seconde. Elle prouve en revanche
            # que l'utilisateur parle : l'orbe passe au vert. Sur le fil Live,
            # c'est aussi la seule confirmation d'une reprise de parole.
            await self._transcript_barge_in(str((event.payload or {}).get("text") or ""))
            await self._note_user_voice()
        elif event.message_type == "realtime.assistant_transcript_delta":
            # Ce que JARVIS dit, pour reconnaître son propre écho transcrit.
            self._note_assistant_text(str((event.payload or {}).get("text") or ""))
            await self._call(self.on_ambient)
        elif event.message_type == "realtime.brain_pending":
            # Le cerveau se met au travail, annoncé par la façade duplex faute
            # de transcription finale sur le fil Live. Les deux faits sont
            # posés dans l'ordre : d'abord « le cerveau réfléchit », puis la
            # couleur qui en découle — sans quoi la surface dériverait encore
            # du dernier bloc audio.
            pending = bool((event.payload or {}).get("pending", True))
            await self._note_brain_pending(pending)
            if pending:
                # Le fournisseur confie un travail : l'utilisateur vient de
                # s'adresser à JARVIS. Sur le fil classique c'est la
                # transcription finale qui vaut engagement ; le fil Live n'en
                # émet pas, et cette délégation en est l'équivalent. Sans
                # elle, un tour dont le travail finit sans un mot laisserait
                # l'engagement périmé, et l'orbe repasserait au bleu.
                self._last_engaged = self._clock()
                await self._call(self.on_addressed)
                await self._call(self.on_thinking)
        elif event.message_type == "realtime.response_done":
            response_had_audio, self._response_had_audio = self._response_had_audio, False
            status = str(event.payload.get("status") or "")
            if _optional_text((event.payload or {}).get("speech_id")) is not None:
                # Une sortie qui porte une demande de parole est celle du
                # cerveau : il a rendu sa réponse, il ne tient plus la main sans
                # parler. Une sortie sans `speech_id` est un réflexe de surface,
                # qui ne dit rien du tour en cours — et ne doit donc pas
                # désarmer le barge-in pendant que le cerveau réfléchit encore.
                self._release_brain_floor()
            self._canonical_playback(event.payload, terminal=True)
            self._release_playback_output(event)
            if not self._output_live():
                # Plus rien ne joue : fin de parole de JARVIS. Un barge-in en
                # attente n'a plus rien à couper, la voix suivante repart à
                # plein volume, et la conversation reste engagée.
                if self._barge_pending or self._barge_confirming:
                    self._barge_pending = False
                    self._barge_confirming = False
                    self._barge_pending_ducked = False
                    self._barge_counters = None
                    self._barge_pending_token += 1
                self._barge_rejected_at = None
                self._barge_rejections = 0
                self._set_output_gain(1.0)
                if response_had_audio:
                    self._last_playback_end = self._clock()
                    self._last_engaged = self._last_playback_end
            # Avant tout traitement local : c'est la fin de cette sortie
            # qui libère l'ordonnanceur, y compris quand la réponse
            # s'arrête sur un appel d'outil.
            await self._notify_output(event)
            if self._tool_result_pending:
                # Cette réponse-ci s'arrête sur l'appel d'outil ; le tour
                # se terminera sur celle que le résultat vient de créer.
                self._tool_result_pending = False
                return False
            if self.continuous:
                # Le tour est clos, pas la session : le prochain commit
                # du VAD serveur ouvrira le suivant sur le même micro.
                # Le drapeau de commit ne garde plus rien ici — en
                # legacy il protégeait le mute d'une réponse qu'on
                # n'avait pas demandée ; en continu la conséquence est
                # un retour à l'écoute, et s'y fier laisserait la
                # projection bloquée sur « speaking » après une réponse
                # interrompue par la parole de l'utilisateur.
                self._input_submitted = False
            elif not self._input_submitted:
                return False
            if response_had_audio:
                await self._call(self.on_response_done)
                return False
            # Réponse muette : faux départ du VAD annulé par la parole
            # qui a suivi, échec fournisseur, quota... Sans ce retour la
            # session resterait « thinking » jusqu'au délai d'activité
            # utile — quatre-vingt-dix secondes d'écran figé sans un mot.
            self._trace(
                "voice.response_silent",
                "Le fournisseur a terminé sans audio : tour clos sans réponse vocale",
                level="warning",
                data={
                    "conversation_id": self.conversation_id,
                    "status": status or "unknown",
                    "code": "realtime_response_without_audio",
                },
            )
            await self._rescue_undelivered_answer()
            await self._call(self.on_response_done or self.on_mute)
        elif event.message_type == "realtime.speech_started":
            payload = event.payload or {}
            if self._input_gated() and not self._admit_provider_segment(_optional_text(payload.get("item_id"))):
                analysis = getattr(self.session, "analysis", None)
                if analysis is not None and payload.get("item_id"):
                    analysis.reject_item(str(payload["item_id"]), "owner_unverified")
                # Solo Owner : le fournisseur n'a pu entendre que du silence
                # ou un reste d'avant la garde. Défense en profondeur — ni
                # parole utilisateur, ni mesure, ni barge-in.
                return False
            # Borne de départ de la mesure 1, posée avant toute
            # décision : que ce segment coupe la parole de JARVIS ou
            # ouvre un tour, le délai jusqu'au premier son rendu est le
            # même chiffre pour l'utilisateur.
            self._open_speech_segment()
            self._segment_mono = (time.monotonic(), None)
            near_playback = (
                self._output_live()
                or bool(getattr(self.audio, "far_end_recent", False))
                or self._clock() - self._last_playback_end < self.ECHO_WINDOW_S
            )
            self._last_segment_near_playback = near_playback
            item_id = _optional_text(payload.get("item_id"))
            if item_id:
                self._segment_near_playback[item_id] = near_playback
                while len(self._segment_near_playback) > 16:
                    self._segment_near_playback.pop(next(iter(self._segment_near_playback)))
                analysis = getattr(self.session, "analysis", None)
                if analysis is not None and (self._input_gated() or not near_playback or self._barge_in_allowed()):
                    analysis.allow_item(item_id, str(uuid.uuid4()))
            if self.continuous:
                await self._note_user_speech(True)
            if self.continuous and self._floor_live():
                if self.barge_in_authority is BargeInAuthority.OWNER:
                    # Solo Owner : seul le propriétaire confirmé localement
                    # coupe. Ce signal peut venir de n'importe quelle voix ;
                    # il corrèle, il ne coupe pas (D09) — et vérificateur
                    # perdu, il ne coupe pas davantage (tâche 07).
                    if self._owner_authority():
                        self._note_provider_speech(jarvis_audible=True)
                elif self._local_decides_barge_in():
                    # Décision locale : le fournisseur corrèle, il ne coupe pas.
                    pass
                elif self._barge_pending:
                    # Confirmation d'un candidat acoustique : c'est lui qui a
                    # ouvert la garde, donc le fournisseur a pu n'entendre que
                    # l'écho. Couper seulement si la parole dure.
                    await self._confirm_sustained_barge_in()
                elif self._barge_in_allowed():
                    # Barge-in : JARVIS parle et l'utilisateur enchaîne. Le
                    # chemin legacy, half-duplex, ne peut pas se trouver
                    # dans cet état — il garde donc exactement sa trace.
                    if getattr(self.audio, "has_echo_guard", False):
                        # Garde ouverte sans candidat enregistré : c'est encore
                        # elle qui a laissé passer ce que le fournisseur a
                        # entendu, donc peut-être l'écho de JARVIS. Même preuve
                        # de durée et d'énergie que partout ailleurs (18/09/2026).
                        self._barge_pending = True
                        self._barge_pending_ducked = False
                        self._barge_pending_token += 1
                        await self._confirm_sustained_barge_in()
                    else:
                        await self._barge_in()
                elif self._late_barge_confirmation():
                    # Confirmation arrivée juste après la fenêtre du candidat :
                    # c'est encore lui. Même preuve de durée qu'à l'heure.
                    self._trace(
                        "voice.barge_in_late_confirmation",
                        "Parole confirmée par le fournisseur juste après la fenêtre : candidat repris",
                        data={"conversation_id": self.conversation_id,
                              "session_id": str(getattr(self.session, "session_id", "")) or None,
                              "late_ms": round((asyncio.get_running_loop().time() - (self._barge_rejected_at or 0.0)) * 1000)},
                    )
                    self._barge_rejected_at = None
                    self._barge_pending = True
                    self._barge_pending_ducked = False
                    self._barge_pending_token += 1
                    await self._confirm_sustained_barge_in()
                else:
                    # Garde fermée : le fournisseur n'a entendu que du
                    # silence ou de l'écho. Couper JARVIS ici, c'est le
                    # laisser s'interrompre lui-même.
                    self._trace(
                        "voice.barge_in_ignored",
                        "Début de parole signalé alors que la garde d'écho était fermée : JARVIS continue",
                        data={"conversation_id": self.conversation_id,
                              "session_id": str(getattr(self.session, "session_id", "")) or None,
                              "code": "speech_started_behind_echo_guard"},
                    )
            elif self.continuous or (self.auto_turn and not self._input_submitted):
                if self.continuous and self._owner_stopped_at is not None and self._owner_authority():
                    # Le VAD du fournisseur rattrape une coupure du propriétaire.
                    self._note_provider_speech(jarvis_audible=False)
                self._trace(
                    "voice.speech_started",
                    "Speech detected by server VAD",
                    data={"conversation_id": self.conversation_id},
                )
        elif event.message_type == "realtime.speech_stopped":
            if self._segment_mono is not None and self._segment_mono[1] is None:
                self._segment_mono = (self._segment_mono[0], time.monotonic())
            if self.continuous:
                await self._note_user_speech(False)
            if self._barge_confirming:
                await self._settle_confirmation_on_speech_end()
        elif event.message_type == "realtime.input_committed":
            if self.continuous:
                # Sans parole, pas de commit : si `speech_stopped` s'est
                # perdu, c'est ici que l'utilisateur a fini de parler.
                await self._note_user_speech(False)
                if self._barge_confirming:
                    # Même raisonnement qu'à `speech_stopped`, pour le cas où
                    # celui-ci s'est perdu : une fenêtre de preuve ouverte
                    # pendant la réflexion se tranche, elle ne se jette pas.
                    await self._settle_confirmation_on_speech_end()
            if self.auto_turn and self.continuous:
                # Le micro reste ouvert : c'est le VAD serveur qui
                # découpe les tours, et fermer le flux ici condamnerait
                # la session au tour unique. Un commit qui arrive alors
                # qu'une réponse joue encore est une interruption
                # légitime, pas un segment perdu : la lecture a déjà été
                # coupée et l'historique tronqué sur
                # `realtime.speech_started` (voir `_barge_in`).
                self._input_submitted = True
                self._trace(
                    "voice.input_submitted",
                    "Server VAD closed a turn inside the continuous session",
                    data=self._input_metrics(),
                )
                if self._engaged():
                    # Le commit du VAD ne dit rien de l'adressage : il tombe
                    # sur n'importe quelle phrase prononcée dans la pièce.
                    # Hors conversation engagée, afficher « traitement » ici
                    # fait croire à l'utilisateur que JARVIS s'est déclenché
                    # pour lui. On attend le classement du transcript, qui
                    # posera lui-même « thinking » si le tour était adressé.
                    await self._call(self.on_thinking)
            elif self.auto_turn and not self._input_submitted:
                self._input_submitted = True
                # The provider already holds the turn; releasing the microphone
                # here keeps the speakers from feeding the next VAD segment.
                await self._close_input()
                self._trace(
                    "voice.input_submitted",
                    "Server VAD closed the turn and requested a response",
                    data=self._input_metrics(),
                )
                await self._call(self.on_thinking)
            elif self.auto_turn:
                # Le micro était déjà fermé : ce segment est la suite de
                # phrase que le VAD a coupée, et le fournisseur l'a mise
                # dans un tour que personne n'écoute. Le tracer est la
                # seule façon de voir, après coup, qu'on a été coupé.
                self._trace(
                    "voice.input_dropped",
                    "Segment capté après la clôture du tour : il ne sera pas traité",
                    level="warning",
                    data={
                        "conversation_id": self.conversation_id,
                        "code": "audio_input_after_commit",
                    },
                )
        elif event.message_type == "realtime.transcript":
            return await self._handle_transcript(event)
        elif event.message_type == "realtime.assistant_transcript":
            text = str(event.payload.get("text") or "").strip()
            speech_id = str(event.payload.get("speech_id") or "")
            if getattr(self.session, "canonical_history", False):
                # Generation is recorded by the canonical facade (Core ledger,
                # and the `voice.assistant.generated` journal line). No second
                # assistant-history writer and no declaration that text played.
                if text and not speech_id and self.continuous:
                    self._recent_reflexes.append(text)
                self._undelivered_answer = None
                return False
            if text and speech_id:
                # Cette réponse restitue une demande de parole du
                # cerveau : c'est l'ordonnanceur qui persiste le tour,
                # avec la provenance `brain.speech` et le texte
                # autoritaire (spec section 15). Écrire ici aussi
                # persisterait le même tour deux fois, dont une fois
                # sous une provenance fausse.
                self._undelivered_answer = None
                self._trace("voice.assistant", text, data={"speech_id": speech_id, "provenance": SpeechProvenance.BRAIN.value})
                await self._call(self.on_addressed)
            elif text:
                # JARVIS a parlé : le résultat de l'outil est arrivé
                # jusqu'à l'utilisateur, plus rien à sauver.
                self._undelivered_answer = None
                self._trace("voice.assistant", text)
                # Un tour assistant reste légitime par ce chemin
                # (Décision 30). En continu on l'étiquette : ce que la
                # surface prononce d'elle-même est un réflexe, pas la
                # parole du cerveau (spec section 15).
                if self.continuous:
                    self._recent_reflexes.append(text)
                    await self.core.append_turn(
                        self.conversation_id,
                        kind="assistant",
                        content=text,
                        metadata={"provenance": SpeechProvenance.SURFACE_REFLEX.value},
                    )
                else:
                    await self.core.append_turn(self.conversation_id, kind="assistant", content=text)
                await self._call(self.on_addressed)
        elif event.message_type == "realtime.tool_call":
            await self._handle_tool_call(event)
        elif event.message_type == "realtime.error":
            error = event.payload.get("error") or {}
            if isinstance(error, dict):
                code = str(error.get("code") or "unknown_error")
                message = str(error.get("message") or error)
            else:
                code = "unknown_error"
                message = str(error)
            if code in BENIGN_PROVIDER_ERRORS:
                self._trace(
                    "voice.barge_in_degraded",
                    f"Annulation de la sortie refusée par le fournisseur: {message}",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "code": code},
                )
                return False
            if self._clock() - self._control_sent_at <= self.CONTROL_ERROR_WINDOW_S:
                # Refus d'une annulation ou d'une troncature que nous venons
                # d'envoyer (« Audio content of 4450ms is already shorter
                # than 23868ms », 11/09) : le son est déjà coupé, seul
                # l'historique du fournisseur reste approximatif. Voice ne
                # doit pas tomber pour ça.
                self._trace(
                    "voice.barge_in_degraded",
                    f"Commande d'interruption refusée par le fournisseur: {message}",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "code": code},
                )
                return False
            if code in RECOVERABLE_PROVIDER_ERRORS:
                self._trace(
                    "voice.provider_refused",
                    f"Demande refusée par le fournisseur, session maintenue: {message}",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "code": code},
                )
                return False
            self._trace("provider.error", message, level="error", data={"code": code})
            raise RuntimeError(f"Realtime provider error [{code}]: {message}")
        return False

    async def _handle_transcript(self, event: ProtocolEnvelope) -> bool:
        self._voice_segment_open = False
        # La preuve locale appartient au segment que ce transcript clôt ; le
        # suivant repart de zéro.
        self._turn_evidence = None
        self._closing_segment_voice_ms = self._measure_segment_voice_ms()
        self._closing_segment_local_voice, self._segment_local_voice = self._segment_local_voice, None
        self._segment_counters = self._frame_counters()
        self._closing_segment_mono, self._segment_mono = self._segment_mono, None
        try:
            return await self._handle_admitted_transcript(event)
        finally:
            discard = getattr(self.session, "discard_transcript", None)
            if callable(discard):
                discard(_optional_text(event.payload.get("item_id")))

    #: Raisons d'écarter un transcript qui désignent la sortie de JARVIS, et
    #: elles seules : le segment venait des haut-parleurs, pas de la pièce. Une
    #: hésitation, un bruit de bureau ou une langue improbable viennent, eux,
    #: bien du micro de près — les apprendre comme de l'écho rendrait JARVIS
    #: sourd à l'utilisateur.
    ECHO_EVIDENCE_REASONS = frozenset({"echo", "residual_echo", "playback_hallucination", "hallucination"})

    def _learn_echo_from_dropped_segment(self, reason: str, *, near_playback: bool) -> None:
        """Le transcript prouve après coup que ce segment était l'écho de JARVIS.

        Le détecteur n'apprenait qu'au *rejet* d'un candidat. Un candidat
        **confirmé** puis coupé ne lui apprenait donc rien, et le même niveau
        d'écho rouvrait la garde phrase après phrase — la boucle observée sur
        haut-parleurs le 18/09/2026. C'est ici que la preuve arrive : le
        couplage remonte juste assez pour que cet écho-là ne passe plus, et il
        redescend de lui-même dès que JARVIS reparle sans être coupé.
        """

        if not near_playback or reason not in self.ECHO_EVIDENCE_REASONS:
            return
        levels = self._near_end_levels()
        self._release_near_end(learn=True)
        self._trace(
            "voice.echo_learned",
            "Segment écarté comme écho : le couplage du détecteur rattrape le niveau entendu",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "code": f"echo_learned_{reason}", "reason": reason, **levels},
        )

    def _admit_canonical_transcript(self, item_id: str | None, *, source_correlation_id: str | None = None) -> None:
        admit = getattr(self.session, "admit_transcript", None)
        if callable(admit):
            admit(item_id, source_correlation_id=source_correlation_id)

    # -- autorité d'un tour en PRESENTATION (Slice 04, P2/P3/P10) -------------

    def _live_presentation_turns(self):
        """Le service de tour adressé de la séance PRESENTATION vivante, ou `None`.

        Lu à chaque transcript, jamais gardé. `None` veut dire « aucune séance »
        (SIMPLE, entrée ratée, refus d'architecture) et ramène **exactement** le
        routage d'avant : c'est ce qui garde SIMPLE identique octet pour octet
        (D14).

        Un lecteur qui lève est dit à `error` et rend une séance **illisible**
        (`_UnreadablePresentationTurns`) : vocatif seulement (rework Slice 04,
        F3). Ne pas savoir s'il y a une séance ne rend pas à la salle
        l'autorité qu'une séance lui retirerait.
        """

        reader = self.presentation_turns
        if reader is None or not self.continuous:
            return None
        try:
            return reader() if callable(reader) else reader
        except Exception as exc:  # noqa: BLE001 - une lecture ratée ne fait pas taire JARVIS
            self._trace(
                "voice.presentation_turn_unreadable",
                f"Séance PRESENTATION illisible : {type(exc).__name__} — seul le vocatif est entendu",
                level="error",
                data={"conversation_id": self.conversation_id, "code": "presentation_turn_unreadable",
                      "exception_type": type(exc).__name__},
            )
            return _UnreadablePresentationTurns()

    def _presentation_window_live(self, turns) -> bool:  # noqa: ANN001
        """La fenêtre explicite est-elle ouverte ? Sans la consommer (P12).

        Illisible : fermée. Le côté sûr est celui de D03 — la salle n'acquiert
        pas d'autorité parce qu'un service ne répond pas ; le vocatif, lui,
        reste entendu.
        """

        probe = getattr(turns, "window_live", None)
        try:
            if not callable(probe):
                raise TypeError("window_live is missing")
            return bool(probe())
        except Exception as exc:  # noqa: BLE001 - fenêtre illisible : fermée, et dit
            self._trace(
                "voice.presentation_window_unreadable",
                f"Fenêtre adressée illisible, tenue pour fermée : {type(exc).__name__}",
                level="error",
                data={"conversation_id": self.conversation_id, "code": "presentation_window_unreadable",
                      "exception_type": type(exc).__name__},
            )
            return False

    def _presentation_authority(self, turns, text: str) -> TurnAuthority:  # noqa: ANN001
        """La règle P2, appliquée **avant** tout routage. Ne consomme rien."""

        if not text:
            return TurnAuthority.AMBIENT
        return decide_turn_authority(
            window_live=self._presentation_window_live(turns),
            vocative=is_vocative_address(text),
        )

    def _open_presentation_turn(self, turns, text: str, correlation_id: str):  # noqa: ANN001
        """Ouvrir le tour **avant** de le soumettre (P3). Rend `(autorité, plan)`.

        Un refus de fenêtre retire l'autorité, sauf vocatif ; tout autre refus,
        ou un service qui lève, laisse le tour autorisé sans plan — la fenêtre
        était là au moment de la décision.
        """

        vocative = is_vocative_address(text)
        try:
            result = turns.open(text, correlation_id=correlation_id)
        except Exception as exc:  # noqa: BLE001 - un tour adressé en panne n'avale pas la parole
            self._trace(
                "voice.presentation_turn_open_failed",
                f"Ouverture du tour adressé en échec : {type(exc).__name__}",
                level="error",
                data={"conversation_id": self.conversation_id, "correlation_id": correlation_id,
                      "code": "presentation_turn_open_failed", "exception_type": type(exc).__name__},
            )
            # F4 : la fenêtre a servi cette phrase-ci, même ratée. Laissée
            # vivante, elle autorisait la phrase suivante de la salle.
            self._consume_presentation_window(turns, "presentation_turn_open_failed")
            return authority_after_open(None, applied=False, vocative=vocative), None
        applied = bool(getattr(result, "applied", False))
        plan = getattr(result, "plan", None) if applied else None
        authority = authority_after_open(getattr(result, "code", None), applied=applied, vocative=vocative)
        return authority, plan

    def _consume_presentation_window(self, turns, code: str) -> None:  # noqa: ANN001
        """Épuiser la fenêtre après une ouverture qui a levé (F4). Ne lève jamais."""

        consume = getattr(turns, "consume_window", None)
        try:
            if not callable(consume):
                raise TypeError("consume_window is missing")
            consume(code)
        except Exception as exc:  # noqa: BLE001 - épuiser ne doit pas casser la session
            self._trace(
                "voice.presentation_window_not_consumed",
                f"Fenêtre adressée non épuisée après l'échec d'ouverture : {type(exc).__name__}",
                level="error",
                data={"conversation_id": self.conversation_id, "code": "presentation_window_not_consumed",
                      "exception_type": type(exc).__name__},
            )

    def _presentation_brain_context(self, plan, correlation_id: str) -> dict[str, object] | None:  # noqa: ANN001
        """La projection du tour, prête à partir avec lui (Slice 05, P4). `None` sinon.

        Validée **ici**, avant l'envoi, par la même forme fermée que Core
        applique (`BrainPresentationContext`) : un contexte que Core refuserait
        ferait refuser **le tour** en 400, et la demande de l'utilisateur serait
        perdue pour une affaire de contexte. Hors forme, le tour part sans lui,
        et la trace le dit — avec un code, jamais la parole.
        """

        context = getattr(plan, "context", None)
        project = getattr(context, "to_brain_context", None)
        if not callable(project):
            return None
        try:
            return BrainPresentationContext.from_payload(project()).to_payload()
        except Exception as exc:  # noqa: BLE001 - un contexte hors forme ne retient pas le tour
            self._trace(
                "voice.presentation_context_dropped",
                "Contexte de séance hors forme : le tour part sans lui",
                level="error",
                data={"conversation_id": self.conversation_id, "correlation_id": correlation_id,
                      "code": "presentation_context_invalid", "exception_type": type(exc).__name__},
            )
            return None

    def _conclude_presentation_turn(self, opened: tuple[object, object], correlation_id: str | None) -> None:
        """Solder un tour ouvert que Core a refusé : personne d'autre ne le fera."""

        turns, plan = opened
        if plan is None:
            return
        try:
            turns.conclude(correlation_id or "")  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - solder ne doit pas casser la session
            self._trace(
                "voice.presentation_turn_conclude_failed",
                f"Tour adressé refusé par Core, non soldé : {type(exc).__name__}",
                level="error",
                data={"conversation_id": self.conversation_id, "correlation_id": correlation_id,
                      "code": "presentation_turn_conclude_failed", "exception_type": type(exc).__name__},
            )

    async def _presentation_ambient(self, text: str) -> bool:
        """Un segment de la salle, en PRESENTATION : rien d'autre qu'un compte (P2, P10).

        Ni tour cerveau, ni admission, ni `on_addressed`, ni réarmement. Et
        **aucun texte** : la ligne `voice.transcript` porte la longueur et la
        décision, la phrase ne va nulle part. La voie ambiante de la séance a
        déjà la parole de la salle, par son propre micro et sa propre mémoire.
        """

        self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
        self._trace(
            "voice.transcript",
            "Parole de la salle (PRESENTATION) : ni tour, ni texte",
            data={"addressing": TurnAuthority.AMBIENT.value, "chars": len(text)},
        )
        await self._decide_floor("unaddressed")
        await self._call(self.on_ambient)
        await self._rest_surface()
        return False

    async def _handle_admitted_transcript(self, event: ProtocolEnvelope) -> bool:
        item_id = _optional_text(event.payload.get("item_id"))
        if self._input_gated() and not self._segment_from_owner(item_id):
            # Solo Owner : l'identité passe avant l'adressage, et jamais par
            # le texte. Un segment que le propriétaire n'a pas ouvert n'est
            # ni tracé (pas de texte au journal), ni tour, ni activité utile.
            self._drop_input("transcript_unverified")
            await self._decide_floor("unaddressed")
            await self._call(self.on_ambient)
            await self._rest_surface()
            return False
        # Borne de départ de la mesure 2. Prise avant le classement
        # d'adressage : ce qui est chronométré est le chemin complet
        # « transcript complet → Core a accepté », décision de
        # surface comprise.
        self._latency.mark(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
        text = str(event.payload.get("text") or "").strip()
        near_playback = self._segment_was_near_playback(item_id)
        engaged = self._engaged() if self.continuous else None
        decision = self.classifier.classify(text, active=True, engaged=engaged)
        # Slice 04 (P2) : une séance PRESENTATION vit. L'autorité est décidée
        # ici, avant la trace, le filtre de bruit, la voie du doute, l'admission
        # directe et la soumission : la forme de la phrase ne décide plus rien,
        # seule une fenêtre explicite ou le vocatif l'autorisent. Sans séance,
        # `turns` est `None` et rien de ce bloc n'existe.
        turns = self._live_presentation_turns()
        authority: TurnAuthority | None = None
        if turns is not None:
            authority = self._presentation_authority(turns, text)
            if not authority.admits_turn:
                return await self._presentation_ambient(text)
            # Adressée explicitement : le doute de forme ne s'applique plus.
            decision = AddressingDecision.ADDRESSED
        # F2 (rework Slice 04) : sur la voie cerveau d'une séance vivante, la
        # décision d'autorité n'est **définitive** qu'à l'ouverture du tour —
        # la fenêtre vue vivante ici peut expirer avant `open()`. La ligne qui
        # porte le texte attend donc cette décision : écrite plus tôt, elle
        # laissait au journal la phrase d'une salle finalement refusée.
        transcript_after_open = turns is not None and not self.direct_conversation
        if not transcript_after_open:
            self._trace("voice.transcript", text or "<empty>", data={
                "addressing": decision.value, **({} if authority is None else {"authority": authority.value})})
        if self.continuous and text:
            reason = noise_reason(text, near_playback=near_playback)
            if reason is None and near_playback and self._echo.is_echo(text):
                reason = "echo"
            if reason is not None:
                # Ce n'est pas un propos de l'utilisateur : ni tour, ni
                # réarmement du délai, et l'écran revient à l'écoute.
                self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
                self._learn_echo_from_dropped_segment(reason, near_playback=near_playback)
                # Issue 002 (2026-09), Slice 11 : le motif et la longueur, jamais
                # les mots. Un segment écarté peut être la salle (PRESENTATION)
                # ou une hallucination sur la voix d'un tiers ; `trace.jsonl`
                # n'a pas de rotation.
                self._trace(
                    "voice.transcript_dropped",
                    _DROPPED_TRANSCRIPT_MESSAGE,
                    data={
                        "conversation_id": self.conversation_id,
                        "reason": reason,
                        "near_playback": near_playback,
                        "code": f"transcript_{reason}",
                        "chars": len(text),
                    },
                )
                await self._decide_floor("noise")
                await self._call(self.on_ambient)
                await self._rest_surface()
                return False
        logprob = mean_logprob(event.payload.get("logprobs"))
        voice_ms = self._closing_segment_voice_ms
        since_playback = self._clock() - self._last_playback_end
        since_playback_ms = round(since_playback * 1000) if math.isfinite(since_playback) else None
        if self.continuous and text and not self.direct_conversation:
            short = short_turn_reason(text, near_playback=self._short_turn_near_playback(near_playback),
                                      mean_logprob=logprob, local_voice_ms=voice_ms)
            if short is not None:
                # Phrase fantôme possible : un ou deux mots sans preuve d'une
                # vraie voix loin de la lecture ne partent jamais au cerveau —
                # un « OK. » d'écho ou de bruit pourrait valider une action à
                # la place de la personne (carte urgente du 7 décembre 2026).
                # Exception : un ordre d'arrêt dit par-dessus JARVIS avec une
                # vraie voix coupe sa parole (c'est tout son sens), sans tour.
                stopped = (short == "short_near_playback" and is_stop_request(text) and self._output_live()
                           and self.barge_in_authority is BargeInAuthority.ACOUSTIC
                           and voice_ms is not None and voice_ms > 0)
                if stopped:
                    self._trace("voice.barge_in_by_transcript",
                                "Ordre d'arrêt dit pendant la parole de JARVIS : lecture coupée",
                                data={"conversation_id": self.conversation_id, "code": "barge_in_by_transcript",
                                      "evidence": "stop_word", "chars": len(text)})
                    await self._barge_in()
                self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
                self._trace("voice.transcript_dropped", _DROPPED_TRANSCRIPT_MESSAGE, data={
                    "conversation_id": self.conversation_id, "reason": short, "code": f"transcript_{short}",
                    "chars": len(text), "near_playback": near_playback, "since_playback_ms": since_playback_ms,
                    "voice_ms": voice_ms, "mean_logprob": None if logprob is None else round(logprob, 3)})
                await self._decide_floor("noise")
                await self._call(self.on_ambient)
                await self._rest_surface()
                return False
        raw_logprobs = event.payload.get("logprobs")
        self._turn_evidence = {
            "item_id": item_id, "near_playback": near_playback, "since_playback_ms": since_playback_ms,
            "voice_ms": voice_ms, "mean_logprob": None if logprob is None else round(logprob, 3),
            "logprobs": list(raw_logprobs)[:64] if isinstance(raw_logprobs, list) and raw_logprobs else None,
            "_mono": self._closing_segment_mono,
        }
        cut_by = self._transcript_barge_in_evidence(text, near_playback=near_playback)
        if cut_by is not None:
            # La personne a parlé par-dessus JARVIS et la preuve acoustique n'a
            # pas coupé (ou pas encore) : sa phrase, transcrite, passée par les
            # filtres d'écho et de bruit, et portée par une vraie voix locale ou
            # par le nom de l'assistant, coupe la lecture ici, avant de partir
            # au cerveau comme un tour normal. Le reste de la réponse coupée est
            # abandonné (`SpeechScheduler.note_interruption` bloque sa chaîne) ;
            # rien ne reprend tout seul (carte du 7 décembre 2026).
            self._trace(
                "voice.barge_in_by_transcript",
                "Phrase de la personne captée pendant la parole de JARVIS : lecture coupée",
                data={"conversation_id": self.conversation_id,
                      "session_id": str(getattr(self.session, "session_id", "")) or None,
                      "code": "barge_in_by_transcript", "evidence": cut_by, "chars": len(text)},
            )
            await self._barge_in()
            decision = self.classifier.classify(text, active=True, engaged=self._engaged())
        if self.continuous and not self.direct_conversation and decision is AddressingDecision.UNCERTAIN:
            # Décision 44 : décider qu'une demande n'en est pas une
            # est une décision d'intention, et l'intention
            # appartient au cerveau. En continu, un tour complet
            # dont l'adressage est douteux part donc vers Core au
            # lieu d'être jeté, avec la marque du doute.
            #
            # Le doute n'est pas de l'activité utile : on passe par
            # `on_ambient` exactement comme avant, ce qui laisse le
            # minuteur d'inactivité où il est (Décision 10). Router
            # et réarmer sont deux choses distinctes ; seul le
            # cerveau, s'il donne signe de vie sur ce tour, réarmera
            # (Décision 32). Pour la même raison, ni `on_thinking`
            # ni `on_addressed` ne sont appelés, ni aucun accusé de
            # réception : la surface ne doit pas afficher qu'elle
            # travaille pour l'utilisateur sur une phrase qui ne lui
            # était peut-être pas adressée.
            #
            # « Jarvis mute » ne peut pas tomber ici : toute phrase
            # mentionnant un nom (« jarvis », « maestro ») est classée ADDRESSED, donc
            # la commande reste traitée plus bas, avant tout envoi
            # au cerveau, exactement comme avant.
            await self._call(self.on_ambient)
            submitted = await self._submit_brain_turn(
                text,
                provider_item_id=item_id,
                addressing=decision,
            )
            # Le doute appartient au cerveau : le gel attend sa promotion (une
            # intention nouvelle), sous le filet de la bouche.
            await self._decide_floor("uncertain" if submitted else "rejected")
            await self._rest_surface()
            return False
        if decision is not AddressingDecision.ADDRESSED:
            # Entendu, mais pas pour JARVIS : le délai d'activité
            # utile ne bouge pas (Décision 10). AMBIENT est jeté
            # dans les deux modes ; UNCERTAIN ne parvient ici qu'en
            # legacy, où la surface possède les outils et garde son
            # rôle d'arbitre (Décisions 20 et 44).
            if self.continuous and self.direct_conversation and decision is AddressingDecision.UNCERTAIN:
                # Conversation directe : pas de cerveau pour trancher le doute,
                # la phrase n'est pas traitée. Le dire, au lieu de se taire.
                self._trace(
                    "voice.transcript_dropped",
                    _DROPPED_TRANSCRIPT_MESSAGE,
                    data={"conversation_id": self.conversation_id, "reason": "uncertain_direct",
                          "code": "transcript_uncertain_direct", "chars": len(text)},
                )
            await self._decide_floor("unaddressed")
            await self._call(self.on_ambient)
            if self.continuous:
                # Segment sans parole : plus rien ne ramènerait l'écran de
                # « thinking » (posé au commit) vers l'écoute — ou vers la
                # veille, si rien n'a été adressé à JARVIS depuis un moment.
                await self._rest_surface()
            return False
        normalized = " ".join(text.casefold().replace(",", " ").split())
        # La ponctuation de transcription ne change pas la commande vocale.
        # Garder toutes les lettres (y compris non latines) et les mots en
        # plus : une négation ou une mention de la commande n'est pas un mute.
        if is_sleep_command(text):
            if transcript_after_open:
                # Un vocatif : autorisé sans ouvrir de tour, la décision est prise.
                self._trace("voice.transcript", text, data={
                    "addressing": decision.value, "authority": TurnAuthority.VOCATIVE_ADDRESS.value})
            self._admit_canonical_transcript(item_id)
            await self._call(self.on_mute)
            return True
        opened: tuple[object, object] | None = None
        presentation_correlation: str | None = None
        presentation_context: dict[str, object] | None = None
        if turns is not None and not self.direct_conversation:
            # P3 : le tour est ouvert **avant** d'être soumis, sous la
            # corrélation même que la soumission portera. L'ouverture consomme
            # la fenêtre (un tour par fenêtre) ; l'ordonnanceur reçoit le plan
            # et ne rouvre pas. La voie directe garde son ordre (P12) : Core
            # rend l'identité du tour à l'admission, et le tour s'ouvre alors,
            # avant que la réponse soit demandée.
            presentation_correlation = self._brain_correlation_id(item_id)
            authority, plan = self._open_presentation_turn(turns, text, presentation_correlation)
            if not authority.admits_turn:
                self._latency.forget(LATENCY_BRAIN_TURN_ACCEPTED, self.conversation_id)
                self._trace(
                    "voice.transcript_dropped",
                    "Fenêtre adressée refusée à l'ouverture : la phrase reste à la salle",
                    data={"conversation_id": self.conversation_id, "reason": "presentation_window_refused",
                          "code": "transcript_presentation_window_refused", "chars": len(text)},
                )
                await self._decide_floor("unaddressed")
                await self._call(self.on_ambient)
                await self._rest_surface()
                return False
            self._trace("voice.transcript", text, data={
                "addressing": decision.value, "authority": authority.value})
            opened = (turns, plan)
            # P4 : la projection part **avec** le tour. Sur la voie directe (P12)
            # il n'y a pas de tour cerveau : le modèle temps réel répond seul, et
            # aucun canal ne lui porte ce contexte (voir
            # `docs/presentation-addressed-turn.md`).
            if plan is not None:
                presentation_context = self._presentation_brain_context(plan, presentation_correlation)
        if self.direct_conversation:
            if not item_id:
                self._trace("voice.conversation.admission_failed", "Direct input identity missing", level="warning",
                            data={"code": "voice_input_identity_missing"})
                await self._decide_floor("rejected")
                await self._call(self.on_listening)
                return False
            try:
                accepted = await self.session.admit_conversation(self.core, self.conversation_id, item_id, addressing=decision)
            except asyncio.CancelledError:
                analysis = getattr(self.session, "analysis", None)
                if analysis is not None:
                    analysis.reject_item(item_id, "admission_cancelled")
                raise
            except Exception as exc:
                analysis = getattr(self.session, "analysis", None)
                if analysis is not None:
                    analysis.reject_item(item_id, "admission_failed")
                self._trace("voice.conversation.admission_failed", "Direct input admission failed", level="error",
                            data={"code": "voice_admission_failed", "exception_type": type(exc).__name__})
                await self._decide_floor("rejected")
                await self._call(self.on_listening)
                return False
            # Slice 07 : classer le tour **avant** de proposer la reponse. Sur
            # cette voie il n'y a pas de tour cerveau, donc pas de
            # `_last_correlation_id` : l'identite du tour est celle que
            # l'admission vient de rendre, la meme que l'ordonnanceur lira dans
            # `source.correlation_id`. Le faire apres laisserait la politique de
            # manifestation juger une reponse dont elle ignore le tour, ce qui
            # rendait les architectures typees completement muettes en
            # PRESENTATION.
            await self._note_addressed_turn(text, accepted.source.correlation_id)
            # Callback merely queues the source-bound candidate. Stop/source
            # checks remain inside the existing output scheduler and first write.
            if self.on_conversation is not None:
                self.on_conversation(input_item_ids=(item_id,), source=accepted.source)
            self._last_engaged = self._clock()
            await self._call(self.on_thinking)
            await self._call(self.on_addressed)
            return False
        if self.continuous:
            # Chemin autoritaire unique : persistance et dépêche du
            # cerveau en une seule opération côté Core.
            submitted = await self._submit_brain_turn(
                text, provider_item_id=item_id, correlation_id=presentation_correlation,
                presentation_context=presentation_context,
            )
            self._last_engaged = self._clock()
        else:
            submitted = False
            await self._append_legacy_user_turn(text)
            self._admit_canonical_transcript(item_id)
        if self.continuous:
            # Refusé : la file reprend. Accepté : le gel attend l'intention
            # nouvelle de Core, jamais une supposition de la surface.
            await self._decide_floor("addressed" if submitted else "rejected")
        if self.continuous and not submitted:
            # Core a refusé le tour : aucune réponse ne viendra.
            if opened is not None:
                self._conclude_presentation_turn(opened, presentation_correlation)
            await self._note_brain_pending(False)
            await self._call(self.on_listening)
            return False
        if self.continuous:
            # Le tour est parti au cerveau : à partir d'ici, et jusqu'à ce que
            # sa propre parole s'ouvre, il réfléchit — quoi qu'il se dise
            # entre-temps.
            await self._note_brain_pending(True)
        await self._call(self.on_thinking)
        if self._pending_action_id is not None and normalized in {"oui", "non", "yes", "no"}:
            result = await self.core.confirm_action(self._pending_action_id, text)
            if result.get("disposition") != "confirm":
                self._pending_action_id = None
            await self.session.send_context("Jarvis Core confirmation result: " + str(result))
        await self._call(self.on_addressed)
        if self.continuous:
            await self._note_addressed_turn(text, self._last_correlation_id, opened=opened,
                                            context_projected=self._last_submit_context_delivered)
            await self._request_reflex(text)
        return False

    async def _handle_tool_call(self, event: ProtocolEnvelope) -> None:
        call_id = str(event.payload.get("call_id") or "")
        name = str(event.payload.get("name") or "")
        from jarvis.runtime.back_brain_delegation import BACK_BRAIN_DELEGATE
        if self.direct_conversation and name == BACK_BRAIN_DELEGATE:
            # This only schedules bounded Core admission; it never awaits the
            # independent job and does not block provider/input consumption.
            if not self.session.dispatch_back_brain(self.core, self.conversation_id, call_id):
                # Liaison Surface -> Core coupée (graphe d'architecture) : la raison le dit, ce n'est pas un manque de
                # capacité de Core (I-001 S01-4, `docs/architecture-graph.md` § 3).
                disabled = getattr(self.session, "back_brain_delegation_disabled", False) is True
                reason = "back_brain_delegation_disabled" if disabled else "back_brain_capacity"
                await self.session.send_back_brain_tool_result(call_id, {"status": "unavailable", "reason": reason})
            return
        arguments = event.payload.get("arguments") if isinstance(event.payload.get("arguments"), dict) else {}
        if call_id and call_id in self._dispatched_calls:
            self._trace(
                "tool.duplicate",
                name,
                level="warning",
                data={"call_id": call_id, "code": "tool_call_already_dispatched"},
            )
            return
        if call_id:
            self._dispatched_calls.add(call_id)
        tool_started_at, tool_started = utc_now(), time.monotonic()
        self._trace("tool.call", name, data={"call_id": call_id, "arguments": arguments,
                                            **self._tool_event(ConversationEventType.TOOL_CALL_STARTED, call_id, name,
                                                               at=tool_started_at)})
        # Le délai d'activité utile mesure l'attente de l'utilisateur,
        # pas la durée d'un outil : tant que celui-ci travaille, la
        # session ne doit pas pouvoir être coupée sous ses pieds.
        # Ce drapeau ne couvre plus que les outils que le bridge
        # exécute lui-même. En mode continu, le travail long a
        # quitté ce processus : il n'est plus « en vol » ici, et
        # rien de ce qui suit ne dure.
        self.tool_in_flight = True
        try:
            if name == CLAUDE_TOOL:
                result = self._brain_owns_the_request() if self.continuous else await self._call_claude(arguments)
            elif self.continuous:
                result = self._surface_tools_are_closed(name, call_id=call_id)
            else:
                result = await self.core.call_tool(name, arguments, conversation_id=self.conversation_id)
        except BaseException as exc:
            # No `tool.result` line follows: the span still closes (no trace_ref), then the error goes on.
            self._tool_event(ConversationEventType.TOOL_CALL_FINISHED, call_id, name, at=utc_now(),
                             started_at=tool_started_at, started=tool_started, journal_kind=None,
                             status="cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
                             error_class=type(exc).__name__)
            raise
        finally:
            self.tool_in_flight = False
        self._trace("tool.result", name, data={
            "call_id": call_id, "result": result,
            **self._tool_event(ConversationEventType.TOOL_CALL_FINISHED, call_id, name, at=utc_now(),
                               started_at=tool_started_at, started=tool_started,
                               status=_tool_status(result))})
        action_id = result.get("action_id")
        self._pending_action_id = str(action_id) if result.get("disposition") == "confirm" and action_id else None
        self._tool_result_pending = True
        await self.session.send_tool_result(call_id, result)

    async def _rescue_undelivered_answer(self) -> None:
        """Sauver la réponse de Claude quand la voix ne peut plus la porter.

        Une tâche de plusieurs minutes qui aboutit puis se perd parce que le
        websocket s'est fermé entre-temps, c'est le pire des cas : l'utilisateur
        a attendu et n'a rien — ni voix, ni texte, ni erreur. Elle est donc
        écrite dans la conversation et dans la liste d'erreurs du Control
        Center, qui est le seul canal encore debout à ce stade.

        Sans objet en mode continu, et retiré de ce mode : la réponse n'a jamais
        transité par ce processus. Elle est produite, persistée et publiée par
        Core, qui survit à la fermeture de la session vocale (Décision 11).
        Écrire ici reviendrait à réintroduire une seconde écriture concurrente
        de celle de Core, exactement ce que la Décision 06 interdit.
        """
        if self.continuous:
            return
        answer, self._undelivered_answer = self._undelivered_answer, None
        if not answer:
            return
        self._trace(
            "claude.answer_undelivered",
            answer[:300],
            level="error",
            data={"conversation_id": self.conversation_id, "code": "claude_answer_undelivered"},
        )
        if getattr(self.session, "canonical_history", False):
            return  # Available result remains diagnostic; it was never heard.
        try:
            await self.core.append_turn(self.conversation_id, kind="assistant", content=answer)
        except Exception:
            # Core est peut-être tombé lui aussi ; la trace ci-dessus suffit.
            pass

    async def run(self) -> None:
        if hasattr(self.audio, "on_capture_signal"):
            # Parole proche entendue par la capture duplex : premier temps du
            # barge-in (voir `_on_near_end`).
            self.audio.on_capture_signal = self._on_capture_signal
        if self.barge_in_authority is BargeInAuthority.OWNER:
            # Solo Owner (tâche 07) : la garde est au propriétaire dès le
            # premier bloc capté, flux fermé — pas un seul bloc brut ne part
            # avant l'abonnement à son état.
            self._set_owner_gate(True)
        await self.audio.start()
        self._trace(
            "audio.start",
            "Realtime microphone and speaker opened",
            data={"input_device": self.audio.input_device, "output_device": self.audio.output_device},
        )
        self._input_task = asyncio.create_task(self.audio.pump_input(self.session), name="jarvis-realtime-mic")
        try:
            await self._call(self.on_listening)
            await self._consume(self.session.events())
        finally:
            input_task, self._input_task = self._input_task, None
            if input_task is not None:
                input_task.cancel()
                await asyncio.gather(input_task, return_exceptions=True)
            closed = await self.audio.close()
            self._trace("audio.cleanup_pending" if closed is False else "audio.stop",
                        "Audio device cleanup pending" if closed is False else "Realtime microphone and speaker closed",
                        data={"cleanup_pending": closed is False})
