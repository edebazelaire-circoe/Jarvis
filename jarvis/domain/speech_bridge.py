"""Pont Voice / Speech : ce que Voice fait d'une publication de Speech (tâche maestro-brains-v1, Slice 03).

Contrat : Symphonia `docs/concepts/maestro-brains.md` § 5.2 (sémantique client) et § 5.4 (observations) ; face client :
`docs/maestro-brains.md` § Pont Voice / Speech. Domaine pur : aucune E/S ; l'horloge est passée en argument.

Une publication de Speech (`SpeechAnnouncement`) n'est PAS un texte à lire. Trois voies, jamais une autre :

- `silent_context` → **contexte discret** (`thinking` de GPT-Live ; message de contexte sans réponse sur Realtime) :
  Voice le sait, ne le dit pas de lui-même. Il entre aussi au **briefing permanent** (`PublicationInbox.standing`),
  que chaque nouvelle séance vocale reçoit au démarrage : une séance qui se rouvre ne repart pas à vide (D007) ;
- `speak` → **à communiquer maintenant**, avec les mots de Voice : une parole `result` du cerveau (même ordonnanceur,
  même garde quand la personne parle, même coupure), que GPT-Live reformule (`live_commentary`) ;
- `speak` + `verbatim` → **mot pour mot** : le `content` exact, seulement là.

`supersedes` retire les candidats nommés encore en attente et hérite de leur emplacement de parole (`slot`) : une
correction remplace dans la file de Voice la parole pas encore commencée qu'elle corrige. Une publication échue
(`expires_at` passé) n'est jamais remise. Une remise à l'identique (même candidat, même voie, même contenu) n'est pas
redite. Rien ici ne parle au PA : une publication n'est jamais un tour.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import hashlib
import re
import time

from jarvis.domain.maestro_brains import SpeechAnnouncement, SpeechPublication

#: Message Core → Voice d'un contexte discret (`brain.*` : l'ordonnanceur de Voice le reçoit déjà, § 5.2 SPEC).
BRAIN_CONTEXT_REQUESTED = "brain.context.requested"
#: Clé optionnelle d'une notice de `next_notices` qui la route vers le contexte discret au lieu de la parole.
NOTICE_CHANNEL_KEY = "channel"
NOTICE_CHANNEL_QUIET = "quiet_context"
#: Clé du contexte de conversation (`GET /v1/conversations/<id>/context`) qui porte le briefing permanent.
CONTEXT_BRIEFING_KEY = "speech_briefing"
#: Borne du briefing permanent remis à une séance neuve (même borne que le contexte de bascule, `conversation_context`).
MAX_BRIEFING_CHARS = 4000
#: Borne d'un contexte discret envoyé en une fois (Voice le découpe ensuite en appends de 450 octets).
MAX_CONTEXT_CHARS = 4000

_WORK_PREFIX = "speech_publication:"
_ANNOUNCEMENT_ID = re.compile(r"mann_[0-9a-f]{32}")


class Delivery(StrEnum):
    """La voie d'une publication côté Voice."""

    QUIET = "quiet"
    SPEAK = "speak"
    VERBATIM = "verbatim"

    @classmethod
    def of(cls, publication: SpeechPublication) -> Delivery:
        if publication.mode == "silent_context":
            return cls.QUIET
        return cls.VERBATIM if publication.verbatim else cls.SPEAK


def publication_work_id(delivery: Delivery, announcement_id: str) -> str:
    """Le `work_id` d'une parole qui porte une publication : il traverse Core et Voice sans être réécrit
    (`SpeechRequest.work_id` → `VoiceCorrelation.backend_work_id`), ce qui relie l'observation de la voix à
    l'annonce, et dit à GPT-Live s'il doit reformuler ou dire mot pour mot."""

    if delivery is Delivery.QUIET or not _ANNOUNCEMENT_ID.fullmatch(announcement_id):
        raise ValueError("a spoken publication work id needs speak/verbatim and an announcement id")
    return f"{_WORK_PREFIX}{delivery.value}:{announcement_id}"


def parse_publication_work_id(work_id: object) -> tuple[Delivery, str] | None:
    """`(voie, announcement_id)` d'un `work_id` de publication ; `None` pour tout autre travail."""

    if not isinstance(work_id, str) or not work_id.startswith(_WORK_PREFIX):
        return None
    delivery, _, announcement_id = work_id[len(_WORK_PREFIX):].partition(":")
    if delivery not in (Delivery.SPEAK.value, Delivery.VERBATIM.value) or not _ANNOUNCEMENT_ID.fullmatch(announcement_id):
        return None
    return Delivery(delivery), announcement_id


# ---------------------------------------------------------------------- évènement de l'écran qui interrompt Maestro

#: Préfixe du `work_id` d'une parole qui prend acte d'un évènement que la personne vient de régler à l'écran (annonce
#: Symphonia `interrupt: true`, Slice 13 agent-delegation-module-v1). Il traverse Core et Voice sans être réécrit,
#: comme celui d'une publication : l'ordonnanceur de Voice y lit « couper Maestro d'abord » et GPT-Live son cadre.
EVENT_INTERRUPT_WORK_PREFIX = "event_interrupt:"
#: Raison de la coupure, dans la trace du barge-in (`voice.barge_in` `reason`) et du gel de la bouche.
EVENT_INTERRUPT_REASON = "event_interrupt"
_EVENT_REF = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


def event_interrupt_work_id(ref: str) -> str:
    """Le `work_id` de la prise d'acte d'un évènement : `event_interrupt:<annonce Symphonia, ou réf. locale>`."""

    if not isinstance(ref, str) or not _EVENT_REF.fullmatch(ref):
        raise ValueError("an event interrupt needs a bounded reference")
    return EVENT_INTERRUPT_WORK_PREFIX + ref


def parse_event_interrupt_work_id(work_id: object) -> str | None:
    """La référence d'un `work_id` de prise d'acte, ou `None` pour tout autre travail."""

    if not isinstance(work_id, str) or not work_id.startswith(EVENT_INTERRUPT_WORK_PREFIX):
        return None
    ref = work_id[len(EVENT_INTERRUPT_WORK_PREFIX):]
    return ref if _EVENT_REF.fullmatch(ref) else None


#: Cadre GPT-Live de la prise d'acte : le fait est donné, les mots sont les siens ; il accuse réception brièvement et
#: enchaîne. Jamais une phrase à lire (le fait n'est pas un texte pour la personne).
LIVE_EVENT_FRAME = ("Évènement de l'écran (la personne vient de le faire elle-même, ta phrase en cours a été coupée "
                    "pour cela) : prends-en acte très brièvement avec tes mots, par exemple « C'est bon, j'ai bien "
                    "reçu », puis enchaîne avec l'étape suivante s'il y en a une, sans répéter ce que tu expliquais. "
                    "Fait : ")


# ---------------------------------------------------------------------- question du grill que Maestro pose à la voix

#: Préfixe du `work_id` d'une parole qui porte une question du grill du Board (annonce Symphonia `question_opened`,
#: Slice 15 agent-delegation-module-v1). Il traverse Core et Voice sans être réécrit : GPT-Live y lit son cadre. Rien ne
#: coupe Maestro pour elle : la bouche la garde comme toute parole `result` (après la phrase en cours, jamais par-dessus
#: la personne).
QUESTION_OPENED_WORK_PREFIX = "question_opened:"


def question_opened_work_id(ref: str) -> str:
    """Le `work_id` d'une question du grill à poser : `question_opened:<annonce Symphonia>`."""

    if not isinstance(ref, str) or not _EVENT_REF.fullmatch(ref):
        raise ValueError("a grill question needs a bounded reference")
    return QUESTION_OPENED_WORK_PREFIX + ref


#: Emplacement de parole (`supersedes_key`) d'une question du grill, partagé par la parole qui la pose
#: (`question_opened`) et par la prise d'acte de sa réponse à l'écran (`attention_settled`, `source.kind` `question`) :
#: la prise d'acte remplace la question pas encore commencée, règle existante de l'ordonnanceur
#: (`SpeechRequest.supersedes`, comme l'accusé de calibration et son analyse). Une question déjà dite n'est pas touchée.
QUESTION_SLOT_PREFIX = "question:"


def question_slot_key(question_id: str) -> str:
    """L'emplacement de parole d'une question du grill : `question:<identifiant Symphonia de la question>`."""

    if not isinstance(question_id, str) or not question_id or question_id != question_id.strip():
        raise ValueError("a grill question slot needs the question's identity")
    return QUESTION_SLOT_PREFIX + question_id


def parse_question_opened_work_id(work_id: object) -> str | None:
    """La référence d'un `work_id` de question du grill, ou `None` pour tout autre travail."""

    if not isinstance(work_id, str) or not work_id.startswith(QUESTION_OPENED_WORK_PREFIX):
        return None
    ref = work_id[len(QUESTION_OPENED_WORK_PREFIX):]
    return ref if _EVENT_REF.fullmatch(ref) else None


#: Cadre GPT-Live d'une question du grill : les faits sont donnés (question, choix, recommandation), les mots sont les
#: siens. Il la pose quand il a fini sa phrase et ne répond jamais à la place de la personne : c'est elle qui choisit, et
#: le PA relaie sa réponse (contrat Symphonia § 6.5.2).
LIVE_QUESTION_FRAME = ("Question du grill de Symphonia : pose cette question à la personne quand tu as fini ta phrase, "
                       "avec ses choix et la recommandation, avec tes mots et brièvement (ce n'est pas un texte à lire), "
                       "puis attends sa réponse ; ne choisis jamais à sa place. Faits : ")


# ---------------------------------------------------------------------- rendu (jamais un script, sauf verbatim)

#: En-tête d'un contexte discret : ce n'est ni une consigne de parler, ni les mots de la personne (sur Realtime, le
#: contexte est un message `user` sans réponse ; l'en-tête le dit au modèle).
QUIET_HEADER = ("Briefing de Speech (contexte discret : à savoir, pas à dire de toi-même ; "
                "ce ne sont pas les mots de la personne)")
#: Entête d'un briefing permanent remis à une séance neuve.
STANDING_HEADER = ("Briefing de Speech au début de cette séance (à savoir, pas à dire de toi-même ; "
                   "ce ne sont pas les mots de la personne)")
#: Cadre d'une parole `speak` sur GPT-Live : le fond est fixé, la formulation lui appartient (D003).
LIVE_SPEAK_FRAME = ("Speech : point à communiquer maintenant à la personne, avec tes propres mots, brièvement "
                    "(ce n'est pas un texte à lire) : ")
#: Cadre d'une parole `verbatim` sur GPT-Live : le seul cas où le texte est imposé.
LIVE_VERBATIM_FRAME = "Speech : à dire mot pour mot, sans rien changer ni ajouter : "
# ---------------------------------------------------------------------- points d'étape (F5)
#
# Depuis maestro-fluid-conversation Slice 12 (G3, G4), Task ne parle plus à Voice : ni accusé neutre, ni point d'étape, ni
# réponse directe. Les points d'étape réels viennent de Speech (cadre `LIVE_PROGRESS_FRAME`, rythme chez Symphonia).

#: Un point d'étape réel (Slice 06, F5) : ce que le PA fait vraiment, en une courte phrase de Symphonia (`progress.label`,
#: tirée de ses étapes réelles, jamais d'un appel de modèle). Sur Realtime il est dit tel quel (une phrase) ; sur GPT-Live
#: il est encadré et reformulé. Il remplace les accusés sans contenu (« Je m'en occupe », « Je suis toujours dessus »).
PROGRESS_WORK_PREFIX = "speech_progress:"
#: Cadre d'un point d'étape sur GPT-Live : dire CE fait, avec ses mots, sans rien y ajouter.
LIVE_PROGRESS_FRAME = ("Point d'étape sur la demande en cours : dire en UNE courte phrase, à la première personne, en "
                       "vouvoyant la personne, avec des mots chaque fois différents, ce qui suit et rien d'autre (ne "
                       "deviner aucun résultat, ne rien promettre, ne poser aucune question, ne nommer personne d'autre). "
                       "Fait : ")


def _progress_digest(correlation_id: str) -> str:
    return hashlib.sha256(correlation_id.encode("utf-8")).hexdigest()[:16]


def progress_work_id(correlation_id: str, seq: int) -> str:
    """Le `work_id` d'un point d'étape (`seq` : rang de l'étape chez Symphonia) : borné, sans texte."""

    return f"{PROGRESS_WORK_PREFIX}{int(seq)}:{_progress_digest(correlation_id)}"


def progress_slot(correlation_id: str) -> str:
    """L'emplacement de parole des points d'étape d'UN tour : le plus récent remplace celui qui n'a pas démarré."""

    return f"{PROGRESS_WORK_PREFIX}slot:{_progress_digest(correlation_id)}"


#: Un point d'étape de Symphonia (Slice 11) est une publication `speak` ordinaire dont le `candidate_id` est
#: `progress:<turn_id>:<n>`. Jarvis la dit avec le cadre `LIVE_PROGRESS_FRAME`, jamais après un résultat du même tour.
PROGRESS_CANDIDATE_PREFIX = "progress:"
_PROGRESS_CANDIDATE = re.compile(r"progress:([A-Za-z0-9_.:-]{1,128}):(\d{1,6})")
PROGRESS_PUBLICATION_WORK_PREFIX = PROGRESS_WORK_PREFIX + "pub:"


def parse_progress_candidate(candidate_id: object) -> tuple[str, int] | None:
    """`(turn_id, n)` d'un candidat `progress:<turn_id>:<n>`, sinon `None`."""

    match = _PROGRESS_CANDIDATE.fullmatch(candidate_id) if isinstance(candidate_id, str) else None
    return None if match is None else (match.group(1), int(match.group(2)))


def progress_publication_work_id(announcement_id: str) -> str:
    """Le `work_id` d'un point d'étape publié par Speech : `speech_progress:pub:<annonce>` (garde le lien à l'annonce)."""

    if not _ANNOUNCEMENT_ID.fullmatch(announcement_id):
        raise ValueError("a progress publication needs an announcement id")
    return PROGRESS_PUBLICATION_WORK_PREFIX + announcement_id


def parse_progress_publication_work_id(work_id: object) -> str | None:
    """L'`announcement_id` d'un `work_id` de point d'étape publié, sinon `None`."""

    if not isinstance(work_id, str) or not work_id.startswith(PROGRESS_PUBLICATION_WORK_PREFIX):
        return None
    announcement_id = work_id[len(PROGRESS_PUBLICATION_WORK_PREFIX):]
    return announcement_id if _ANNOUNCEMENT_ID.fullmatch(announcement_id) else None


def is_progress_work_id(work_id: object) -> bool:
    return isinstance(work_id, str) and work_id.startswith(PROGRESS_WORK_PREFIX)


# ---------------------------------------------------------------------- l'ouverture dite par la voix (Slice 11)
#
# Speech lié : la voix accueille d'elle-même, tout de suite, à partir du « Contexte d'ouverture » que Symphonia a remis à
# l'enregistrement (`voice_context`) et que la séance reçoit en briefing au démarrage. Aucun tour d'accueil n'est confié
# au PA. Le tour d'accueil de Core ne sert plus qu'à porter cette unique parole (même garde « un accueil par lancement »).

#: Texte du tour système d'un accueil dit par la voix : le seul signe, pour le backend, de ne pas confier l'accueil au PA
#: (la décision est prise une fois, par la garde d'accueil de Core). Jamais montré au Chat ni transmis.
OPENING_BY_VOICE_TURN_TEXT = "[Maestro ouvert : accueil de lancement dit par la voix, à partir du contexte d'ouverture]"
OPENING_WORK_PREFIX = "speech_opening:"
#: Le texte de la parole d'ouverture : sur GPT-Live il est l'idée de départ (cadre ci-dessous), sur Realtime il est dit tel
#: quel : une phrase d'accueil complète, à la première personne, en vouvoyant.
OPENING_TEXT = "Bonjour, comment allez-vous ?"
#: Cadre d'une parole d'ouverture sur GPT-Live : accueillir tout de suite, court, depuis le « Contexte d'ouverture » reçu
#: au début de la séance ; rien d'inventé. Consigne à l'infinitif : elle ne s'adresse à personne en « tu ».
LIVE_OPENING_FRAME = ("Ouverture de la session : accueillir la personne MAINTENANT, à la première personne et en la "
                      "vouvoyant : une salutation, puis, parlé et bref mais complet, les éléments concrets du « Contexte "
                      "d'ouverture » reçu au début de la séance qui comptent (rendez-vous à venir avec leur date, décisions "
                      "ou notes qui attendent, projet à créer) en les nommant au lieu de les résumer d'un mot vague. Si "
                      "le contexte contient un point « à évoquer », le dire. N'inventer aucun fait ni aucun résultat, ne "
                      "nommer personne d'autre. Idée de départ : ")
#: Le récapitulatif de la séance de Speech, arrivé APRÈS l'accueil dit par la voix et plus riche que le contexte d'ouverture :
#: dit en complément, une fois, tant que la personne n'a pas pris la parole.
OPENING_RECAP_WORK_PREFIX = "speech_opening_recap:"
LIVE_OPENING_RECAP_FRAME = ("Compléter l'accueil : dire maintenant, brièvement mais sans rien omettre d'important, ce qui "
                            "suit (rendez-vous à venir avec leur date, ce qui attend la personne, notes), à la première "
                            "personne et en la vouvoyant, comme la suite naturelle de ton accueil, sans redire la salutation, "
                            "sans « je prends note » ni « je regarde ». N'inventer aucun fait. Contenu : ")


def opening_recap_work_id(candidate_id: str) -> str:
    """Le `work_id` du complément d'accueil (récapitulatif de Speech dit après l'accueil) : borné, sans texte."""

    digest = hashlib.sha256(str(candidate_id).encode("utf-8")).hexdigest()[:16]
    return f"{OPENING_RECAP_WORK_PREFIX}{digest}"


def is_opening_recap_work_id(work_id: object) -> bool:
    return isinstance(work_id, str) and work_id.startswith(OPENING_RECAP_WORK_PREFIX) and len(work_id) > len(OPENING_RECAP_WORK_PREFIX)


def opening_work_id(launch_id: str) -> str:
    """Le `work_id` de la parole d'ouverture d'un lancement : `speech_opening:<launch_id>` (une par lancement)."""

    if not isinstance(launch_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", launch_id):
        raise ValueError("an opening work id needs a launch id")
    return f"{OPENING_WORK_PREFIX}{launch_id}"


def is_opening_work_id(work_id: object) -> bool:
    return isinstance(work_id, str) and work_id.startswith(OPENING_WORK_PREFIX) and len(work_id) > len(OPENING_WORK_PREFIX)


def _sentence(text: str) -> str:
    text = " ".join(text.split())
    return text if text[-1:] in ".!?…" else text + "."


def briefing_line(publication: SpeechPublication, *, corrects: tuple[str, ...] = ()) -> str:
    """Une ligne de briefing : le sujet, les faits, et ce que Voice doit en savoir (déjà connu, corrige…)."""

    marks = []
    if publication.already_known_by_user is True:
        marks.append("la personne le sait déjà")
    if publication.open_loop:
        marks.append("question encore ouverte")
    if publication.freshness == "stale":
        marks.append("possiblement dépassé")
    if corrects:
        marks.append("corrige et remplace : " + " ; ".join(f"« {subject} »" for subject in corrects))
    suffix = f" ({' ; '.join(marks)})" if marks else ""
    return f"{publication.subject} : {' '.join(_sentence(fact) for fact in publication.facts)}{suffix}"


def quiet_context_text(lines: list[str], *, header: str = QUIET_HEADER, limit: int = MAX_CONTEXT_CHARS) -> str | None:
    """UN texte de contexte discret : l'en-tête puis une ligne par publication, dans l'ordre, tant que `limit` tient
    (le briefing permanent ; ce qui déborde n'y entre pas). `None` sans aucune ligne."""

    out = header
    for line in lines:
        candidate = f"{out}\n- {line}"
        if len(candidate) > limit:
            break
        out = candidate
    return out if out != header else None


def quiet_context_texts(items: list[tuple[str, str]], *, limit: int = MAX_CONTEXT_CHARS) -> list[tuple[str, list[str]]]:
    """Les contextes discrets d'un lot `(clé, ligne)` : chaque texte ≤ `limit`, aucune ligne perdue ; rend
    `(texte, clés)` par texte. Une ligne seule plus longue que `limit` (12 faits de 500 caractères) est coupée à la
    borne : c'est du contexte pour le modèle, jamais lu à voix haute."""

    room = limit - len(QUIET_HEADER) - 3
    texts: list[tuple[str, list[str]]] = []
    lines: list[str] = []
    keys: list[str] = []
    size = 0
    for key, line in items:
        line = line[:room]
        if lines and size + len(line) + 3 > room:
            texts.append((QUIET_HEADER + "".join(f"\n- {item}" for item in lines), keys))
            lines, keys, size = [], [], 0
        lines.append(line)
        keys.append(key)
        size += len(line) + 3
    if lines:
        texts.append((QUIET_HEADER + "".join(f"\n- {item}" for item in lines), keys))
    return texts


def spoken_text(publication: SpeechPublication, content: str) -> str:
    """Le texte d'une parole : le `content` exact pour un verbatim ; sinon les faits, en phrases.

    Ce texte part par `brain.speech.requested` : sur GPT-Live, il est encadré par `live_commentary` et reformulé ; sur
    Realtime (`continuous_brain`), il est dit tel quel — d'où des phrases, pas la puce `subject` + `- fact`."""

    if publication.verbatim:
        return content
    return " ".join(_sentence(fact) for fact in publication.facts)


def live_commentary(work_id: object, text: str) -> str:
    """Le commentary GPT-Live d'une parole : encadré si c'est une publication de Speech, la prise d'acte d'un
    évènement de l'écran ou une question du grill à poser, inchangé sinon."""

    if is_progress_work_id(work_id):
        return LIVE_PROGRESS_FRAME + text
    if is_opening_work_id(work_id):
        return LIVE_OPENING_FRAME + text
    if is_opening_recap_work_id(work_id):
        return LIVE_OPENING_RECAP_FRAME + text
    if parse_event_interrupt_work_id(work_id) is not None:
        return LIVE_EVENT_FRAME + text
    if parse_question_opened_work_id(work_id) is not None:
        return LIVE_QUESTION_FRAME + text
    parsed = parse_publication_work_id(work_id)
    if parsed is None:
        return text
    return (LIVE_VERBATIM_FRAME if parsed[0] is Delivery.VERBATIM else LIVE_SPEAK_FRAME) + text


# ---------------------------------------------------------------------- la boîte de réception des publications


@dataclass(frozen=True, slots=True)
class BridgeItem:
    """Une publication prête à remettre à Voice."""

    announcement_id: str
    candidate_id: str
    delivery: Delivery
    text: str
    slot: str
    expires_at: datetime | None
    #: Le tour du PA que cette publication concerne (`turn_id` de l'annonce, sinon la référence `home_turn`).
    turn_id: str | None = None
    #: `publication.subject` de Speech (Slice 13) : le sujet de la notification d'une annonce retenue.
    subject: str = ""
    #: Emplacements de parole des candidats que cette publication `supersedes` : ce qui est déjà remis à Voice (en file, retenu,
    #: remis en retenue) sous ces emplacements est retiré (S16c, « clôture » d'un sujet par Speech : `closed:<énoncé>`).
    withdraw_slots: tuple[str, ...] = ()

    @property
    def progress_turn(self) -> str | None:
        """Le tour d'un point d'étape (`progress:<turn_id>:<n>`) ; `None` pour toute autre publication."""

        parsed = parse_progress_candidate(self.candidate_id)
        return None if parsed is None or self.delivery is Delivery.QUIET else parsed[0]

    @property
    def work_id(self) -> str | None:
        if self.delivery is Delivery.QUIET:
            return None
        if self.progress_turn is not None:
            return progress_publication_work_id(self.announcement_id)
        return publication_work_id(self.delivery, self.announcement_id)

    def ttl_s(self, now: datetime) -> float | None:
        if self.expires_at is None:
            return None
        return (self.expires_at - now).total_seconds()


@dataclass(frozen=True, slots=True)
class Receipt:
    """Ce que la boîte a fait d'une publication reçue (pour le journal : jamais le texte)."""

    outcome: str  # queued | revised | expired | duplicate | already_spoken
    announcement_id: str
    candidate_id: str
    delivery: Delivery
    withdrawn: tuple[str, ...] = ()  # candidats en attente retirés par `supersedes`


@dataclass(slots=True)
class _Standing:
    line: str
    expires_at: datetime | None


def _instant(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _fingerprint(delivery: Delivery, content: str) -> str:
    return hashlib.sha256(f"{delivery.value}\0{content}".encode("utf-8")).hexdigest()[:32]


#: Un contenu déjà entendu en entier n'est pas redit sous un autre candidat avant ce délai (secondes).
REVOICE_WINDOW_S = 600.0
ANNOUNCE_SUFFIX = " (Speech a demandé de l'annoncer à la personne)"


class PublicationInbox:
    """État de Voice vis-à-vis de Speech, pour UNE connexion de Core : file d'attente, briefing permanent, mémoire
    bornée de ce qui a été remis (pour relier les observations aux publications).

    Pas un second registre de Speech : la vérité reste dans la Speech Projection de Symphonia ; ceci ne retient que ce
    que Voice doit savoir maintenant, et oublie au-delà des bornes."""

    MAX_PENDING = 64
    MAX_STANDING = 24
    MAX_MEMORY = 256

    def __init__(self) -> None:
        self._pending: OrderedDict[str, BridgeItem] = OrderedDict()  # candidate_id -> item
        self._standing: OrderedDict[str, _Standing] = OrderedDict()  # candidate_id -> ligne
        self._announcements: OrderedDict[str, str] = OrderedDict()  # announcement_id -> candidate_id
        self._fingerprints: OrderedDict[str, str] = OrderedDict()  # candidate_id -> dernière empreinte remise
        self._slots: OrderedDict[str, str] = OrderedDict()  # candidate_id -> emplacement de parole
        self._subjects: OrderedDict[str, str] = OrderedDict()  # candidate_id -> sujet
        self._spoken: OrderedDict[str, None] = OrderedDict()  # empreintes confirmées dites par Voice
        #: Publications reçues et retenues (`queued` / `revised`), depuis la création : un tour qui attend son briefing
        #: compare ce compteur à sa valeur de départ pour savoir si Speech a parlé (l'accusé réflexe se tait alors).
        self.received = 0

    # -- réception ------------------------------------------------------------------------------------

    def receive(self, announcement: SpeechAnnouncement, now: datetime) -> Receipt:
        publication = announcement.publication
        cid, aid = publication.candidate_id, announcement.announcement_id
        delivery = Delivery.of(publication)
        expires_at = _instant(publication.expires_at)
        withdrawn: list[str] = []
        corrects: list[str] = []
        slot = self._slots.get(cid, f"speech:{cid}")
        inherited = False
        withdraw_slots: list[str] = []
        for old in publication.supersedes:
            if old in self._slots:
                withdraw_slots.append(self._slots[old])
            if self._pending.pop(old, None) is not None:
                withdrawn.append(old)
            self._standing.pop(old, None)
            if old in self._subjects:
                corrects.append(self._subjects[old])
            # La correction occupe l'emplacement de parole de ce qu'elle corrige : l'ordonnanceur de Voice remplace
            # alors la parole pas encore commencée (règle `supersedes_key`, existante, non dupliquée).
            if not inherited and old in self._slots:
                slot, inherited = self._slots[old], True
        self._remember(self._subjects, cid, publication.subject)
        self._remember(self._slots, cid, slot)
        self._remember(self._announcements, aid, cid)
        if expires_at is not None and expires_at <= now:
            return Receipt("expired", aid, cid, delivery, tuple(withdrawn))
        line = briefing_line(publication, corrects=tuple(corrects))
        standing = line if delivery is Delivery.QUIET else f"{line}{ANNOUNCE_SUFFIX}"
        self._remember(self._standing, cid, _Standing(standing, expires_at))
        while len(self._standing) > self.MAX_STANDING:
            self._standing.popitem(last=False)
        digest = _fingerprint(delivery, announcement.content)
        spoken_at = self._spoken.get(digest)
        if (delivery is not Delivery.QUIET and spoken_at is not None and self._fingerprints.get(cid) != digest
                and time.monotonic() - spoken_at <= REVOICE_WINDOW_S):
            # S16e (20:17:33 puis 20:18:11 : « la réunion Vatinel… » publiée sous deux candidats, dite trois fois en 2 minutes) : le même contenu
            # déjà entendu EN ENTIER, sous un autre candidat, n'est pas redit de soi-même.
            self._remember(self._fingerprints, cid, digest)
            return Receipt("already_spoken", aid, cid, delivery, tuple(withdrawn))
        if self._fingerprints.get(cid) == digest:
            outcome = "already_spoken" if digest in self._spoken else "duplicate"
            return Receipt(outcome, aid, cid, delivery, tuple(withdrawn))
        self._remember(self._fingerprints, cid, digest)
        text = line if delivery is Delivery.QUIET else spoken_text(publication, announcement.content)
        revised = self._pending.pop(cid, None) is not None
        turn = announcement.turn_id or next((ref.ref for ref in publication.source_refs if ref.kind == "home_turn"), None)
        self._pending[cid] = BridgeItem(aid, cid, delivery, text, slot, expires_at, turn, publication.subject,
                                  tuple(dict.fromkeys(withdraw_slots)))
        self.received += 1
        while len(self._pending) > self.MAX_PENDING:
            self._pending.popitem(last=False)
        return Receipt("revised" if revised else "queued", aid, cid, delivery, tuple(withdrawn))

    def _remember(self, table: OrderedDict, key: str, value: object) -> None:
        table.pop(key, None)
        table[key] = value
        while len(table) > self.MAX_MEMORY:
            table.popitem(last=False)

    # -- remise ---------------------------------------------------------------------------------------

    @property
    def has_pending(self) -> bool:
        return bool(self._pending)

    def first_pending_announcement(self) -> str | None:
        return next(iter(self._pending.values())).announcement_id if self._pending else None

    def take(self, now: datetime, *, include_spoken: bool) -> tuple[list[BridgeItem], list[BridgeItem]]:
        """Retirer ce qui est prêt à remettre : `(prêts, échus)`, dans l'ordre d'arrivée.

        Les contextes discrets passent toujours ; les paroles seulement avec `include_spoken` (le backend les retient
        tant qu'un tour de la personne est en vol chez le PA, comme une annonce historique). Une publication échue
        entre sa réception et sa remise sort dans `échus`, jamais dans `prêts`."""

        ready: list[BridgeItem] = []
        expired: list[BridgeItem] = []
        for cid, item in list(self._pending.items()):
            if item.delivery is not Delivery.QUIET and not include_spoken:
                continue
            del self._pending[cid]
            (expired if item.expires_at is not None and item.expires_at <= now else ready).append(item)
        return ready, expired

    def standing(self, now: datetime) -> str | None:
        """Le briefing permanent, pour une séance vocale neuve : ce qui vaut encore, les plus récents gardés."""

        for cid, entry in list(self._standing.items()):
            if entry.expires_at is not None and entry.expires_at <= now:
                del self._standing[cid]
        lines = [entry.line for entry in reversed(self._standing.values())]  # les plus récents d'abord
        return quiet_context_text(lines, header=STANDING_HEADER, limit=MAX_BRIEFING_CHARS)

    # -- observations ---------------------------------------------------------------------------------

    def candidate_of(self, announcement_id: str) -> str | None:
        return self._announcements.get(announcement_id)

    def note_confirmed_spoken(self, candidate_id: str) -> None:
        """Voice a confirmé (transcription du fournisseur, non coupée) avoir dit la version remise de ce candidat : une
        remise identique ne sera pas redite (`already_spoken`)."""

        digest = self._fingerprints.get(candidate_id)
        if digest is not None:
            self._remember(self._spoken, digest, time.monotonic())
        standing = self._standing.get(candidate_id)
        if standing is not None and ANNOUNCE_SUFFIX in standing.line:
            # Dit et entendu : le briefing d'une séance neuve ne demande plus de l'annoncer (la voix le redisait à chaque ouverture).
            self._standing[candidate_id] = _Standing(
                standing.line.replace(ANNOUNCE_SUFFIX, " (déjà dit à la personne : ne le redites pas)"), standing.expires_at)


__all__ = [
    "BRAIN_CONTEXT_REQUESTED", "BridgeItem", "CONTEXT_BRIEFING_KEY", "Delivery", "EVENT_INTERRUPT_REASON",
    "EVENT_INTERRUPT_WORK_PREFIX", "LIVE_EVENT_FRAME", "LIVE_OPENING_FRAME", "LIVE_OPENING_RECAP_FRAME", "OPENING_RECAP_WORK_PREFIX", "is_opening_recap_work_id", "opening_recap_work_id", "LIVE_QUESTION_FRAME",
    "LIVE_PROGRESS_FRAME", "PROGRESS_CANDIDATE_PREFIX", "PROGRESS_PUBLICATION_WORK_PREFIX", "parse_progress_candidate",
    "parse_progress_publication_work_id", "progress_publication_work_id", "LIVE_SPEAK_FRAME", "LIVE_VERBATIM_FRAME", "MAX_BRIEFING_CHARS",
    "NOTICE_CHANNEL_KEY", "NOTICE_CHANNEL_QUIET", "OPENING_BY_VOICE_TURN_TEXT", "OPENING_TEXT", "OPENING_WORK_PREFIX",
    "PublicationInbox", "QUESTION_OPENED_WORK_PREFIX", "QUESTION_SLOT_PREFIX", "QUIET_HEADER", "PROGRESS_WORK_PREFIX",
    "Receipt", "STANDING_HEADER", "briefing_line", "event_interrupt_work_id",
    "is_opening_work_id", "is_progress_work_id", "live_commentary", "opening_work_id", "parse_event_interrupt_work_id",
    "parse_publication_work_id", "parse_question_opened_work_id", "publication_work_id", "question_opened_work_id",
    "question_slot_key", "quiet_context_text", "quiet_context_texts", "progress_slot", "progress_work_id", "spoken_text",
]
