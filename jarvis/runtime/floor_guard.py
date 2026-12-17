"""La voix ne coupe jamais la personne (maestro-fluid-conversation, Slice 13).

Deux pièces pures, sans E/S, partagées par la séance Live (`LiveFrontendSession`) et l'ordonnanceur de parole
(`SpeechScheduler`) :

- `FloorGuard` : tant que la personne parle (un mot transcrit depuis moins de `FLOOR_HOLD_S`), l'audio d'une réponse que
  GPT-Live commence (il répond à chaque pause de 0,3 à 0,4 s, `turn_detection: provider_managed`) n'est pas joué. Le
  verdict est pris à la PREMIÈRE trame audible d'une sortie et vaut pour toute la sortie : une sortie coupée n'est jamais
  reprise à mi-phrase. Le fournisseur n'offre aucune annulation native : la sortie est jetée ici, jamais jouée.
- `AnnouncementHold` : une parole de Speech (`speak` / `verbatim`) qui arrive pendant que la personne parle, ou l'a fait il y a
  moins de `HOLD_AFTER_PERSON_S`, n'est pas dite : elle est RETENUE, et la fenêtre de Maestro en montre le sujet avec un
  signal sonore. Elle part quand la personne donne la parole (clic, ou « vas-y », « je t'écoute »…), ou quand elle s'est tue
  assez longtemps et que la voix est libre.

Constantes réglées ICI, seul endroit (mesures de la session du 17/12/2026, 09:18-09:25 UTC).
"""
from __future__ import annotations

import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable

#: Une parole de la personne (mot transcrit) de moins de ce délai : la voix n'ouvre pas de réponse et coupe celle qui joue.
#: Départ du brief : 0,9 s. Mesuré : le fournisseur répond après des pauses de 0,30 à 0,40 s (`quiet_ms` 360-399 des tours
#: `voice_answered`) ; les pauses d'une personne qui réfléchit sont de 0,5 à 0,9 s dans la même trace.
FLOOR_HOLD_S = 0.9
#: Une parole de Speech qui arrive moins de ce délai après la dernière parole de la personne est retenue (annonce), puis dite
#: quand la personne s'est tue ce temps-là et que la voix est libre.
HOLD_AFTER_PERSON_S = 6.0
#: Après un clic ou un « vas-y », la voix a la parole : ses mots ne sont pas jetés par la garde pendant ce délai.
GRANT_S = 3.0
#: Sujet affiché d'une annonce retenue : borne du contrat de Speech (Slice 14 Symphonia), repli sur les premiers mots.
SUBJECT_MAX_CHARS = 60
#: Une relance qui donne la parole tient en peu de mots (« oui je t'écoute », « vas-y dis-moi »).
GO_AHEAD_MAX_WORDS = 6
#: Un PCM16 mono 24 kHz : durée d'un bloc de sortie, pour la trace (`voice.live.floor_held`).
OUTPUT_RATE_HZ = 24000
#: Tampon d'une retenue : 16 s d'audio ; au-delà la sortie est jetée.
MAX_HOLD_BYTES = OUTPUT_RATE_HZ * 2 * 16
PLAY, HOLD, DEFER = "play", "hold", "defer"


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold().replace("’", "'"))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


_GO_AHEAD = re.compile(
    r"^(?:(?:oui|ouais|ok|okay|bon|alors|et|ben|bah|mm+|hum)\s+)*"
    r"(?:vas[- ]?y|allez|dis(?:[- ]moi)?|dites(?:[- ]moi)?|parle|parlez|je\s+(?:t'|vous\s+)?ecoute(?:s)?|"
    r"j'ecoute|oui|ouais|qu'?est[- ]ce\s+(?:qu'?il\s+y\s+a|que\s+(?:tu|vous)\s+(?:voulais|vouliez)\s+(?:me\s+)?dire)|"
    r"c'est\s+quoi|quoi|alors|je\s+t'ecoute|je\s+vous\s+ecoute)"
    r"(?:\s+(?:oui|ouais|ok|alors|maestro|jarvis|dis[- ]moi|dites[- ]moi|vas[- ]?y|je\s+(?:t'|vous\s+)?ecoute|j'ecoute|s'il\s+(?:te|vous)\s+plait))*$")


def is_go_ahead(text: str) -> bool:
    """Vrai quand tout ce que la personne vient de dire donne la parole (« vas-y », « oui ? », « dis-moi », « je t'écoute »)."""

    cleaned = re.sub(r"[?!.,;:…\"«»]", " ", _fold(text or ""))
    cleaned = " ".join(cleaned.split())
    if not cleaned or len(cleaned.split()) > GO_AHEAD_MAX_WORDS:
        return False
    return _GO_AHEAD.match(cleaned) is not None


_CARRY_ON_WORDS = frozenset({
    "non", "rien", "t'inquiete", "inquiete", "inquietes", "continue", "continuez", "poursuis", "poursuivez", "vas-y", "vas", "y", "allez", "oui",
    "ouais", "ok", "okay", "j'ai", "ai", "dit", "dis", "rien", "pas", "laisse", "laissez", "tomber", "pardon", "excuse", "excuse-moi",
    "desole", "desolee", "mais", "oh", "bah", "ben", "hum", "mm", "mmm", "euh", "c'est", "bon", "fait", "je", "n'ai", "t'en", "fais", "pas",
    "ne", "t", "inquiete-toi", "toi", "reprends", "reprenez", "la", "suite", "finis", "finissez", "va", "au", "bout"})
CARRY_ON_MAX_WORDS = 6


def is_carry_on(text: str) -> bool:
    """Le tour de la personne ne dit rien de neuf : vide, un bruit, ou « non rien », « t'inquiète », « continue », « j'ai rien dit ».

    Alors la voix coupée (ou baissée) reprend sa phrase là où elle en était ; sinon la personne a dit quelque chose."""

    cleaned = re.sub(r"[?!.,;:…\"«»]", " ", _fold(text or ""))
    words = cleaned.split()
    if not words:
        return True
    if len(words) > CARRY_ON_MAX_WORDS:
        return False
    return all(word in _CARRY_ON_WORDS for word in words)


_REJECTION = re.compile(
    r"(?:\bc'est bon\b|\bj'ai compris\b|\bon a compris\b|\bta gueule\b|\bferme[- ]la\b|\btais[- ]toi\b|\barrete(?:z)?\b|\blaisse tomber\b|"
    r"\blaissez tomber\b|\bon s'en fout\b|\bje m'en fous\b|\bok ok\b|\bstop\b|\bça suffit\b|\bca suffit\b|\bassez\b|\bj'ai deja entendu\b|"
    r"\bj'ai deja compris\b|\bje sais deja\b|\bc'est deja dit\b|\bpas la peine\b|\bpas besoin\b)")
REJECTION_MAX_WORDS = 9


def is_rejection(text: str) -> bool:
    """La personne a compris / ne veut plus l'entendre (« c'est bon », « j'ai compris », « arrête », « laisse tomber », « ta gueule ») :
    ce que Maestro retenait ou allait redire est abandonné. Un tour court seulement : « arrête la lecture du board » est une demande."""

    cleaned = re.sub(r"[?!.,;:…\"«»]", " ", _fold(text or ""))
    words = cleaned.split()
    if not words or len(words) > REJECTION_MAX_WORDS:
        return False
    return _REJECTION.search(" ".join(words)) is not None


def subject_of(text: str, subject: str | None = None) -> str:
    """Le sujet d'une annonce : le champ `subject` de la publication s'il est là, sinon les premiers mots du texte."""

    chosen = " ".join(str(subject).split()) if isinstance(subject, str) and subject.strip() else ""
    if not chosen:
        # Les premiers mots, jusqu'à la première ponctuation forte, sans la politesse d'ouverture.
        flat = " ".join((text or "").split())
        chosen = re.split(r"(?<=[.!?…:;])\s", flat, maxsplit=1)[0] if flat else ""
    if len(chosen) > SUBJECT_MAX_CHARS:
        cut = chosen[:SUBJECT_MAX_CHARS - 1]
        cut = cut[:cut.rfind(" ")] if " " in cut[SUBJECT_MAX_CHARS // 2:] else cut
        chosen = cut.rstrip(" ,;:.-") + "…"
    return chosen


class FloorGuard:
    """La personne a-t-elle la parole ? Un verdict par sortie de la voix, jamais au milieu d'une sortie admise."""

    def __init__(self, *, hold_s: float = FLOOR_HOLD_S, grant_s: float = GRANT_S,
                 clock_ns: Callable[[], int] = time.monotonic_ns, on_event: Callable[[str, dict], None] | None = None) -> None:
        self.hold_s = hold_s
        self.grant_s = grant_s
        self._clock_ns = clock_ns
        self._on_event = on_event
        self._last_words_ns: int | None = None
        self._grant_ns: int | None = None
        #: Sorties jetées -> millisecondes d'audio jetées ; bornée, les plus anciennes d'abord.
        self._muted: OrderedDict[str, float] = OrderedDict()
        self._admitted: OrderedDict[str, None] = OrderedDict()
        #: Sorties en retenue : instant de la première trame audible, octets tenus.
        self._holds: dict[str, tuple[int, int]] = {}
        self.suppressed_ms_total = 0.0

    # -- la parole de la personne --------------------------------------------------------------------------------

    def note_words(self) -> None:
        """Un mot transcrit de la personne : le délai repart. Une parole reprise après le don de la parole le reprend."""

        now = self._clock_ns()
        if self._grant_ns is not None and (now - self._grant_ns) / 1e9 > 1.0:
            self._grant_ns = None
        self._last_words_ns = now

    def person_age_s(self) -> float | None:
        """Secondes depuis le dernier mot de la personne ; `None` si elle n'a rien dit (ou si la parole vient de lui être donnée)."""

        if self._last_words_ns is None:
            return None
        return max(0.0, (self._clock_ns() - self._last_words_ns) / 1e9)

    def give_floor(self) -> None:
        """Clic ou « vas-y » : la voix parle maintenant, même si ces mots-là sont tout frais."""

        self._grant_ns = self._clock_ns()
        self._last_words_ns = None

    def _granted(self) -> bool:
        return self._grant_ns is not None and (self._clock_ns() - self._grant_ns) / 1e9 <= self.grant_s

    def held(self) -> bool:
        """La personne parle (mot transcrit depuis moins de `hold_s`) et n'a pas donné la parole."""

        age = self.person_age_s()
        return age is not None and age < self.hold_s and not self._granted()

    # -- l'audio de la voix --------------------------------------------------------------------------------------

    def admit(self, output_id: str | None, pcm_bytes: int) -> str:
        """Verdict sur un bloc audible de la sortie `output_id` : `PLAY`, `HOLD` (tenu en tampon) ou `DEFER` (différé : rien n'est joué maintenant, le texte non entendu est gardé par l'appelant).

        Le fournisseur répond en général 0,1 s après le DERNIER mot transcrit (p50 0,1 s, p95 0,8 s, trace du 17/12/2026 : les
        transcriptions retardent sur l'audio) : jeter une réponse qui commence moins de `hold_s` après un mot rendrait la voix
        muette, car GPT-Live ne répond pas deux fois. La première trame audible d'une sortie, pendant que la parole de la personne
        est fraîche, ouvre donc une RETENUE : l'audio (et son transcript) attend. `poll` rend la sortie à son début quand le délai
        est écoulé sans nouveau mot (`release`), ou la jette si la personne a repris la parole pendant la retenue (`drop`).
        """

        key = output_id or ""
        if key in self._muted:
            self._count(key, pcm_bytes)
            return DEFER
        if key in self._holds:
            start, held_bytes = self._holds[key]
            held_bytes += pcm_bytes
            self._holds[key] = (start, held_bytes)
            if held_bytes > MAX_HOLD_BYTES:
                self._defer_hold(key, "hold_buffer_full")
                return DEFER
            return HOLD
        if key in self._admitted:
            if self.held():
                # La personne reprend la parole alors que la voix parle : le reste de cette sortie est jeté (le pont coupe le
                # haut-parleur sur ses mots, `RealtimeConversationBridge._transcript_barge_in`).
                self._mute(key, "person_spoke_during_output")
                self._count(key, pcm_bytes)
                return DEFER
            return PLAY
        if self.held():
            self._holds[key] = (self._clock_ns(), pcm_bytes)
            age = self.person_age_s()
            self._emit("hold", {"output_id": key, "gap_ms": None if age is None else round(age * 1000),
                                "hold_ms": round(self.hold_s * 1000)})
            return HOLD
        self._admit(key)
        return PLAY

    def _admit(self, key: str) -> None:
        self._admitted[key] = None
        while len(self._admitted) > 256:
            self._admitted.popitem(last=False)

    def is_held(self, output_id: str | None) -> bool:
        return (output_id or "") in self._holds

    def _defer_hold(self, key: str, why: str) -> None:
        start, held_bytes = self._holds.pop(key)
        self._muted[key] = held_bytes / 2 / OUTPUT_RATE_HZ * 1000
        self.suppressed_ms_total += self._muted[key]
        self._emit("defer", {"output_id": key, "why": why, "held_ms": round((self._clock_ns() - start) / 1e6),
                            "suppressed_ms": round(self._muted[key])})

    def poll(self) -> list[tuple[str, str]]:
        """Décider des retenues en cours : `[(sortie, "release" | "defer")]`. Appelé à chaque évènement du fournisseur (il émet un
        bloc de silence toutes les 100 ms : pas de minuteur à part)."""

        decided: list[tuple[str, str]] = []
        for key, (start, _bytes) in list(self._holds.items()):
            if self._last_words_ns is not None and self._last_words_ns > start:
                self._defer_hold(key, "person_spoke_again_during_hold")
                decided.append((key, "defer"))
            elif not self.held():
                self._holds.pop(key)
                self._admit(key)
                self._emit("release", {"output_id": key, "delay_ms": round((self._clock_ns() - start) / 1e6)})
                decided.append((key, "release"))
        return decided

    def allow(self, output_id: str) -> None:
        """Une sortie rejouée (reprise d'une phrase coupée) n'est pas une nouvelle réponse : jamais retenue."""

        self._admit(output_id)

    def mute(self, output_id: str | None, why: str) -> None:
        """Écarter une sortie entière (réponse sans objet : la personne n'avait rien à dire)."""

        self._holds.pop(output_id or "", None)
        self._mute(output_id or "", why)

    def _mute(self, key: str, why: str) -> None:
        self._muted[key] = 0.0
        while len(self._muted) > 256:
            self._muted.popitem(last=False)
        age = self.person_age_s()
        self._emit("defer", {"output_id": key, "gap_ms": None if age is None else round(age * 1000), "why": why,
                             "hold_ms": round(self.hold_s * 1000)})

    def _count(self, key: str, pcm_bytes: int) -> None:
        ms = pcm_bytes / 2 / OUTPUT_RATE_HZ * 1000
        self._muted[key] = self._muted.get(key, 0.0) + ms
        self.suppressed_ms_total += ms

    def is_muted(self, output_id: str | None) -> bool:
        return (output_id or "") in self._muted

    def suppressed_ms(self, output_id: str | None) -> float:
        return self._muted.get(output_id or "", 0.0)

    def _emit(self, phase: str, data: dict) -> None:
        if self._on_event is not None:
            try:
                self._on_event(phase, data)
            except Exception:  # noqa: BLE001 - evidence only, never stops the voice
                pass



class AnnouncementHold:
    """Les annonces retenues pendant que la personne parle : un sujet chacune, une notification pour toutes."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._items: OrderedDict[str, str] = OrderedDict()
        self.hold_id: str | None = None
        self.since: float | None = None
        self.released = False

    @property
    def count(self) -> int:
        return len(self._items)

    def add(self, key: str, subject: str) -> bool:
        """Retenir l'annonce `key` ; vrai si elle est nouvelle."""

        if key in self._items:
            return False
        if not self._items:
            self.since = self._clock()
            self.released = False
        self._items[key] = subject
        self.hold_id = f"hold-{int(self._clock() * 1000)}-{len(self._items)}"
        return True

    def discard(self, key: str) -> None:
        self._items.pop(key, None)
        if not self._items:
            self.clear()

    def retain_only(self, keys: set[str]) -> None:
        for key in [key for key in self._items if key not in keys]:
            self._items.pop(key, None)
        if not self._items:
            self.clear()

    def clear(self) -> None:
        self._items.clear()
        self.hold_id = None
        self.since = None
        self.released = False

    def release(self) -> bool:
        """Clic ou go-ahead : ce qui est retenu part. Vrai s'il y avait quelque chose à libérer."""

        if not self._items:
            return False
        self.released = True
        return True

    def view(self) -> dict[str, object] | None:
        """Ce que la fenêtre montre : un sujet seul, ou « N choses » ; `None` quand rien n'est retenu."""

        if not self._items:
            return None
        subjects = list(self._items.values())
        count = len(subjects)
        return {"hold_id": self.hold_id, "count": count, "subject": subjects[0] if count == 1 else None,
                "subjects": subjects[:6],
                "text": (f"Maestro aimerait vous dire quelque chose : {subjects[0]}" if count == 1
                         else f"Maestro a {count} choses à vous dire"),
                "since": self.since}


__all__ = ["AnnouncementHold", "DEFER", "FLOOR_HOLD_S", "HOLD", "PLAY", "FloorGuard", "GO_AHEAD_MAX_WORDS", "GRANT_S", "HOLD_AFTER_PERSON_S",
           "SUBJECT_MAX_CHARS", "CARRY_ON_MAX_WORDS", "is_carry_on", "is_go_ahead", "is_rejection", "subject_of"]
