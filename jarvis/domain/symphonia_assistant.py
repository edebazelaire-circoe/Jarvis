"""Mode assistant Symphonia : le contrat client typé (`docs/symphonia-assistant-mode.md`).

En mode assistant Symphonia, le cerveau principal de Jarvis est l'Assistant personnel (PA) de la personne dans
Symphonia. Le **fil** appartient à Symphonia : `docs/concepts/maestro-interface.md` du dépôt Symphonia (interface
`maestro`, protocole 1). Ce module en est la face client, importée par la Slice 02 (backend cerveau) et la Slice 05
(lanceur, Control Center) de `jarvis-symphonia-pa-integration-v1` :

- le **résolveur de mode** (`resolve_assistant_mode`) : variables d'environnement et options de ligne de commande
  vers un `AssistantModeConfig` figé. Un mode assistant sans URL valable est une **erreur explicite**, jamais un
  retour silencieux au cerveau local ;
- l'**état de connexion** (`ConnectionState`), les **raisons de dégradation** (`DegradedReason`), leur politique de
  reprise, les phrases dites à la personne et les classes d'erreur stables d'un tour ;
- les **enveloppes du fil**, en dataclasses figées avec `to_payload()` / `from_payload()`. Les requêtes que Jarvis
  construit sont des objets fermés ; les réponses de Symphonia sont lues avec tolérance (une clé ajoutée par le
  serveur est ignorée, une clé requise absente ou mal typée est refusée) ;
- la règle de lecture d'une erreur (`refusal_from_payload`) et la réaction à chaque code (`classify_refusal`).

Domaine pur : aucune E/S, aucune horloge, aucun réseau. Le jeton d'un lien de connexion et la valeur du cookie de
session ne figurent jamais dans un message d'erreur ni dans un `repr`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import ipaddress
import json
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from jarvis.domain.errors import ConfigurationError

# ---------------------------------------------------------------------- constantes du protocole

PROTOCOL_VERSION = 1
PROTOCOL_HEADER = "X-Maestro-Protocol"
INTERFACE = "maestro"
CLIENT_NAME = "jarvis"
#: Préfixe de `client_request_id` : la clé d'idempotence d'un tour est `jarvis:<correlation_id>`.
CLIENT_REQUEST_PREFIX = "jarvis:"
MAX_CLIENT_REQUEST_ID_CHARS = 256

SESSIONS_PATH = "/api/maestro/sessions"
LAUNCHER_LINK_PATH = "/api/auth/launcher-link"
MESSAGES_PATH = "/api/assistant/threads/main/messages"
STOP_PATH = "/api/assistant/threads/main/stop"

# ---------------------------------------------------------------------- sélection du mode (PM-D6)

ASSISTANT_MODE_ENV = "JARVIS_ASSISTANT_MODE"
SYMPHONIA_URL_ENV = "JARVIS_SYMPHONIA_URL"
LOGIN_LINK_ENV = "JARVIS_SYMPHONIA_LOGIN_LINK"
LOGIN_LINK_FILE_ENV = "JARVIS_SYMPHONIA_LOGIN_LINK_FILE"
#: Boîte de dépôt d'un lien frais, sous la racine runtime de l'instance (relance par Desktop, renouvellement).
LOGIN_LINK_INBOX = "symphonia-login-link"
CLI_MODE_LOCAL = "local"
CLI_MODE_SYMPHONIA = "symphonia-assistant"
#: Refus stable de tout chemin qui ferait répondre un cerveau local en mode assistant (« un seul cerveau répond », client
#: § 3) : routes de l'agent du Control Center et route Back Brain de Core. Un seul code pour un seul invariant.
LOCAL_BRAIN_REFUSED = "assistant_mode_local_brain_refused"

# ---------------------------------------------------------------------- bornes (contrat Symphonia §§ 5-8)

DEFAULT_LEASE_S = 60
MIN_LEASE_S = 30
MAX_LEASE_S = 300
DEFAULT_WAIT_S = 25
MAX_WAIT_S = 30
MAX_CAPABILITIES = 32
DEFAULT_CAPABILITY_TIMEOUT_S = 20
MAX_CAPABILITY_TIMEOUT_S = 60
MAX_TITLE_CHARS = 80
MAX_DESCRIPTION_CHARS = 600
MAX_SCHEMA_BYTES = 8 * 1024
MAX_OUTPUT_EXAMPLE_BYTES = 4 * 1024
MAX_ARGUMENTS_BYTES = 64 * 1024
MAX_RESULT_BYTES = 64 * 1024

# ---------------------------------------------------------------------- rythme client

#: Sondage du résultat d'un tour (la page Home sonde aussi chaque seconde).
TURN_POLL_INTERVAL_S = 1.0
#: Un tour arrivé pendant `connecting` / `reconnecting` attend au plus ceci que la connexion soit prête.
TURN_CONNECT_GRACE_S = 5.0
#: `reconnecting` devient `degraded` si la session n'est pas rétablie dans ce délai.
RECONNECT_WINDOW_S = 10.0
#: Délai borné de la demande d'arrêt envoyée quand un tour est annulé côté Jarvis.
STOP_TIMEOUT_S = 3.0
#: Paliers de reprise automatique (secondes), plafonnés au dernier.
BACKOFF_STEPS_S: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
#: Reprise lente : la cause ne se règle pas toute seule en quelques secondes (version, droits).
SLOW_RETRY_S = 300.0
#: Attente d'un lien : relecture LOCALE des sources de lien, sans aucun appel réseau.
CREDENTIAL_CHECK_S = 2.0

_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,256}")
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_.:-]{8,128}")
_INSTANCE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_CLIENT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_CAPABILITY_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_CODE = re.compile(r"[A-Za-z0-9_.:-]{1,96}")
_COOKIE_NAME = re.compile(r"symphonia_session(_[0-9]{1,5})?")


class AssistantMode(StrEnum):
    LOCAL = "local"
    SYMPHONIA = "symphonia"


class AssistantModeError(ConfigurationError):
    """Mode assistant refusé à la composition : `code` stable, message sans secret."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class WireError(ValueError):
    """Enveloppe du fil refusée : `code` stable (`maestro_wire_invalid`, `maestro_echo_missing`…)."""

    def __init__(self, message: str, code: str = "maestro_wire_invalid") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------- résolveur de mode


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_symphonia_origin(value: object) -> str:
    """`http(s)://hôte[:port]`, normalisé ; `http` seulement vers la boucle locale.

    Mêmes règles que `SYMPHONIA_PUBLIC_ORIGINS` côté serveur : rien après l'autorité (ni chemin, ni requête, ni
    utilisateur). Le cookie de session voyage avec chaque requête : en clair, il ne quitte jamais la machine.
    """

    text = str(value or "").strip()
    if not text:
        raise AssistantModeError("symphonia_url_missing", f"{SYMPHONIA_URL_ENV} / --symphonia-url est requis en mode "
                                 "assistant Symphonia")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise AssistantModeError("symphonia_url_invalid", f"URL Symphonia illisible : {exc}") from exc
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        raise AssistantModeError("symphonia_url_invalid", "l'URL Symphonia doit être http(s)://hôte[:port]")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise AssistantModeError("symphonia_url_invalid", "l'URL Symphonia ne porte que schéma://hôte[:port] "
                                 "(ni chemin, ni requête, ni identifiant)")
    if scheme == "http" and not _is_loopback(host):
        raise AssistantModeError("symphonia_url_insecure", "une URL Symphonia hors de cette machine doit être en "
                                 "https (le cookie de session ne voyage jamais en clair)")
    shown = f"[{host}]" if ":" in host else host
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{shown}" if port in (None, default) else f"{scheme}://{shown}:{port}"


@dataclass(frozen=True, slots=True)
class AssistantModeConfig:
    """Le mode effectif d'un processus Jarvis, lu une fois à la composition (Core, Control Center, Voix, lanceur)."""

    mode: AssistantMode = AssistantMode.LOCAL
    symphonia_origin: str | None = None
    #: D'où vient le mode : `cli`, `env` ou `default`.
    source: str = "default"

    def __post_init__(self) -> None:
        if not isinstance(self.mode, AssistantMode):
            raise TypeError("mode must be an AssistantMode")
        if self.source not in ("cli", "env", "default"):
            raise ValueError("source must be 'cli', 'env' or 'default'")
        if self.mode is AssistantMode.SYMPHONIA:
            if self.symphonia_origin != normalize_symphonia_origin(self.symphonia_origin):
                raise ValueError("symphonia_origin must be a normalized origin")
        elif self.symphonia_origin is not None:
            raise ValueError("local mode carries no Symphonia origin")

    @property
    def is_symphonia(self) -> bool:
        return self.mode is AssistantMode.SYMPHONIA

    def endpoint(self, path: str) -> str:
        """URL absolue d'une route Symphonia (mode assistant seulement)."""

        if not self.is_symphonia or not path.startswith("/"):
            raise ValueError("endpoint needs Symphonia mode and an absolute path")
        return f"{self.symphonia_origin}{path}"

    def to_environment(self) -> dict[str, str]:
        """Ce que le lanceur transmet à chaque enfant : le mode est toujours explicite, jamais hérité par hasard."""

        if self.is_symphonia:
            return {ASSISTANT_MODE_ENV: AssistantMode.SYMPHONIA.value, SYMPHONIA_URL_ENV: str(self.symphonia_origin)}
        return {ASSISTANT_MODE_ENV: AssistantMode.LOCAL.value}


def resolve_assistant_mode(*, cli_mode: str | None = None, cli_url: str | None = None,
                           environ: Mapping[str, str] | None = None) -> AssistantModeConfig:
    """Mode effectif : la ligne de commande passe devant l'environnement ; rien = mode local.

    `cli_mode` vaut `local` ou `symphonia-assistant` ; `JARVIS_ASSISTANT_MODE` vaut `local` ou `symphonia`. Une URL
    donnée en ligne de commande sans le mode assistant est refusée : une URL seule ne change jamais de cerveau.
    """

    env = environ or {}
    if cli_mode is not None:
        value = str(cli_mode).strip().lower()
        modes = {CLI_MODE_LOCAL: AssistantMode.LOCAL, CLI_MODE_SYMPHONIA: AssistantMode.SYMPHONIA}
        if value not in modes:
            raise AssistantModeError("assistant_mode_invalid",
                                     f"--mode vaut « {CLI_MODE_LOCAL} » ou « {CLI_MODE_SYMPHONIA} »")
        mode, source = modes[value], "cli"
    else:
        value = str(env.get(ASSISTANT_MODE_ENV) or "").strip().lower()
        if value not in ("", AssistantMode.LOCAL.value, AssistantMode.SYMPHONIA.value):
            raise AssistantModeError("assistant_mode_invalid",
                                     f"{ASSISTANT_MODE_ENV} vaut « local » ou « symphonia »")
        mode = AssistantMode(value) if value else AssistantMode.LOCAL
        source = "env" if value else "default"
    if mode is AssistantMode.LOCAL:
        if cli_url is not None:
            raise AssistantModeError("symphonia_url_without_mode",
                                     f"--symphonia-url exige --mode {CLI_MODE_SYMPHONIA}")
        return AssistantModeConfig(AssistantMode.LOCAL, None, source)
    url = cli_url if cli_url is not None else env.get(SYMPHONIA_URL_ENV)
    return AssistantModeConfig(AssistantMode.SYMPHONIA, normalize_symphonia_origin(url), source)


# ---------------------------------------------------------------------- lien de connexion et cookie (PM-D2)


def login_link_token(value: object) -> str:
    """Le jeton d'un Launcher Login Link (le lien complet ou le jeton nu). Le jeton n'apparaît dans aucun message."""

    text = str(value or "").strip()
    token = text
    if "://" in text:
        try:
            tokens = parse_qs(urlsplit(text).query).get("token") or []
        except ValueError:
            tokens = []
        token = tokens[0] if len(tokens) == 1 else ""
    if not _TOKEN.fullmatch(token):
        raise WireError("the login link is not a Launcher Login Link (token missing or malformed)",
                        "login_link_malformed")
    return token


def redemption_url(config: AssistantModeConfig, link: object) -> str:
    """L'URL de rachat, toujours sur l'origine CONFIGURÉE : un jeton ne part jamais vers l'hôte que le lien nomme."""

    return config.endpoint(f"{LAUNCHER_LINK_PATH}?token={quote(login_link_token(link), safe='')}")


def login_link_inbox(runtime_root: Path) -> Path:
    """Boîte de dépôt d'un lien frais pour l'instance de `runtime_root` (consommée puis effacée par Core)."""

    return Path(runtime_root) / LOGIN_LINK_INBOX


@dataclass(frozen=True, slots=True)
class SessionCookie:
    """Le cookie de session Symphonia reçu au rachat : nom et valeur tels quels ; la valeur n'est jamais affichée."""

    name: str
    value: str = field(repr=False)
    expires_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _COOKIE_NAME.fullmatch(self.name):
            raise WireError("the session cookie name is not symphonia_session[_<port>]")
        if not isinstance(self.value, str) or not _TOKEN.fullmatch(self.value):
            raise WireError("the session cookie value is not a session token")
        _aware(self.expires_at, "expires_at")

    def header_value(self) -> str:
        """Valeur de l'en-tête `Cookie`, posée explicitement par le client (aucune jarre de cookies)."""

        return f"{self.name}={self.value}"

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at


def parse_session_cookie(set_cookie: str, *, now: datetime) -> SessionCookie:
    """Un `Set-Cookie` de rachat réussi : `symphonia_session_<port>=<jeton>; …; Max-Age=<s>`."""

    pairs = [part.strip() for part in str(set_cookie or "").split(";")]
    name, sep, value = pairs[0].partition("=") if pairs else ("", "", "")
    if not sep:
        raise WireError("Set-Cookie carries no name=value pair")
    max_age: int | None = None
    for attribute in pairs[1:]:
        key, _, raw = attribute.partition("=")
        if key.strip().lower() == "max-age":
            try:
                max_age = int(raw.strip())
            except ValueError as exc:
                raise WireError("Set-Cookie Max-Age is not an integer") from exc
    if max_age is None or max_age <= 0:
        raise WireError("Set-Cookie carries no positive Max-Age")
    _aware(now, "now")
    return SessionCookie(name.strip(), value.strip().strip('"'), now + timedelta(seconds=max_age))


# ---------------------------------------------------------------------- état de connexion


class ConnectionState(StrEnum):
    CONNECTING = "connecting"
    READY = "ready"
    RECONNECTING = "reconnecting"
    DEGRADED = "degraded"


class DegradedReason(StrEnum):
    SYMPHONIA_UNREACHABLE = "symphonia_unreachable"
    SYMPHONIA_ERROR = "symphonia_error"
    AUTH_REQUIRED = "auth_required"
    SESSION_EXPIRED = "session_expired"
    ACCESS_REFUSED = "access_refused"
    PA_UNAVAILABLE = "pa_unavailable"
    PROTOCOL_MISMATCH = "protocol_mismatch"


class RetryPolicy(StrEnum):
    #: Reprise réseau automatique aux paliers `BACKOFF_STEPS_S`.
    BACKOFF = "backoff"
    #: Aucun appel réseau : relecture locale des sources de lien toutes les `CREDENTIAL_CHECK_S`.
    CREDENTIAL = "credential"
    #: Reprise réseau lente (`SLOW_RETRY_S`) : la cause ne disparaît pas en quelques secondes.
    SLOW = "slow"


RETRY_POLICY: Mapping[DegradedReason, RetryPolicy] = {
    DegradedReason.SYMPHONIA_UNREACHABLE: RetryPolicy.BACKOFF,
    DegradedReason.SYMPHONIA_ERROR: RetryPolicy.BACKOFF,
    DegradedReason.PA_UNAVAILABLE: RetryPolicy.BACKOFF,
    DegradedReason.AUTH_REQUIRED: RetryPolicy.CREDENTIAL,
    DegradedReason.SESSION_EXPIRED: RetryPolicy.CREDENTIAL,
    DegradedReason.ACCESS_REFUSED: RetryPolicy.SLOW,
    DegradedReason.PROTOCOL_MISMATCH: RetryPolicy.SLOW,
}

#: Ce que la personne lit (bandeau rouge) et entend (tour refusé) pour chaque raison.
DEGRADED_MESSAGES: Mapping[DegradedReason, str] = {
    DegradedReason.SYMPHONIA_UNREACHABLE: "Symphonia est injoignable. Je réessaie automatiquement.",
    DegradedReason.SYMPHONIA_ERROR: "Symphonia a rencontré une erreur. Je réessaie automatiquement.",
    DegradedReason.AUTH_REQUIRED: "Je ne suis pas connecté à Symphonia : il faut un nouveau lien de connexion.",
    DegradedReason.SESSION_EXPIRED: "Ma connexion à Symphonia a expiré : elle est à renouveler.",
    DegradedReason.ACCESS_REFUSED: "Symphonia refuse l'accès à ce compte depuis Maestro.",
    DegradedReason.PA_UNAVAILABLE: "L'assistant personnel de Symphonia n'est pas disponible pour le moment.",
    DegradedReason.PROTOCOL_MISMATCH: "Cette version de Maestro et ce serveur Symphonia ne se comprennent pas : "
                                      "une mise à jour est nécessaire.",
}


class TurnFailure(StrEnum):
    """Classes d'erreur stables d'un tour (`brain.work.failed.error_class`) en mode assistant Symphonia."""

    NOT_READY_UNREACHABLE = "symphonia_unreachable"
    NOT_READY_ERROR = "symphonia_error"
    NOT_READY_AUTH = "symphonia_auth_required"
    NOT_READY_SESSION_EXPIRED = "symphonia_session_expired"
    NOT_READY_ACCESS = "symphonia_access_refused"
    NOT_READY_PA = "symphonia_pa_unavailable"
    NOT_READY_PROTOCOL = "symphonia_protocol_mismatch"
    TURN_FAILED = "symphonia_turn_failed"
    TURN_STOPPED = "symphonia_turn_stopped"
    TURN_TIMEOUT = "symphonia_turn_timeout"
    TURN_LOST = "symphonia_turn_lost"
    TURN_REFUSED = "symphonia_turn_refused"


NOT_READY_FAILURE: Mapping[DegradedReason, TurnFailure] = {
    DegradedReason.SYMPHONIA_UNREACHABLE: TurnFailure.NOT_READY_UNREACHABLE,
    DegradedReason.SYMPHONIA_ERROR: TurnFailure.NOT_READY_ERROR,
    DegradedReason.AUTH_REQUIRED: TurnFailure.NOT_READY_AUTH,
    DegradedReason.SESSION_EXPIRED: TurnFailure.NOT_READY_SESSION_EXPIRED,
    DegradedReason.ACCESS_REFUSED: TurnFailure.NOT_READY_ACCESS,
    DegradedReason.PA_UNAVAILABLE: TurnFailure.NOT_READY_PA,
    DegradedReason.PROTOCOL_MISMATCH: TurnFailure.NOT_READY_PROTOCOL,
}

#: Phrase d'erreur dite pour un tour qui échoue une fois parti chez Symphonia (jamais de réponse locale à la place).
TURN_FAILURE_SPEECH: Mapping[TurnFailure, str] = {
    TurnFailure.TURN_FAILED: "L'assistant de Symphonia n'a pas pu traiter la demande.",
    TurnFailure.TURN_STOPPED: "La demande a été arrêtée.",
    TurnFailure.TURN_TIMEOUT: "L'assistant de Symphonia met trop de temps à répondre : j'ai arrêté la demande.",
    TurnFailure.TURN_LOST: "Symphonia a perdu cette demande, sans doute à cause d'un redémarrage.",
    TurnFailure.TURN_REFUSED: "Symphonia a refusé cette demande.",
}


def failure_speech(failure: TurnFailure) -> str:
    """La phrase d'erreur prononcée pour `failure` (une raison de dégradation reprend son message)."""

    for reason, mapped in NOT_READY_FAILURE.items():
        if mapped is failure:
            return DEGRADED_MESSAGES[reason]
    return TURN_FAILURE_SPEECH[failure]


def backoff_delay(attempt: int, policy: RetryPolicy, *, jitter: float = 0.0) -> float:
    """Délai avant la tentative `attempt` (1 = la première après l'échec) ; `jitter` ∈ [-1, 1] → ±20 %."""

    if type(attempt) is not int or attempt < 1:
        raise ValueError("attempt must be an integer >= 1")
    if not -1.0 <= jitter <= 1.0:
        raise ValueError("jitter must lie in [-1, 1]")
    if policy is RetryPolicy.CREDENTIAL:
        return CREDENTIAL_CHECK_S
    base = SLOW_RETRY_S if policy is RetryPolicy.SLOW else BACKOFF_STEPS_S[min(attempt, len(BACKOFF_STEPS_S)) - 1]
    return base * (1.0 + 0.2 * jitter)


# ---------------------------------------------------------------------- erreurs : lecture et réaction


class RefusalReaction(StrEnum):
    #: Passer `degraded` avec la raison donnée.
    DEGRADE = "degrade"
    #: Ré-enregistrer la session Maestro (état `reconnecting`), puis rejouer une fois.
    REREGISTER = "reregister"
    #: Le tour suivi est perdu : l'échouer en `symphonia_turn_lost`.
    TURN_LOST = "turn_lost"
    #: Journaliser et passer (résultat d'action tardif ou inconnu).
    IGNORE = "ignore"


@dataclass(frozen=True, slots=True)
class Refusal:
    """Une réponse en échec de Symphonia, quelle que soit sa forme (contrat Symphonia § 4)."""

    status: int
    code: str
    message: str = ""
    #: `details.reason` quand le serveur le donne (`unclassified_route`, `host`…) ; jamais le reste de `details`.
    reason: str | None = None

    def __post_init__(self) -> None:
        if type(self.status) is not int or not 100 <= self.status <= 599:
            raise ValueError("status must be an HTTP status")
        if not isinstance(self.code, str) or not _CODE.fullmatch(self.code):
            raise ValueError("code must be a stable code")


def refusal_from_payload(status: int, payload: object) -> Refusal:
    """Règle de lecture : `code` de premier niveau s'il est une chaîne, sinon `error.code` ; sinon `http_<statut>`."""

    data = payload if isinstance(payload, dict) else {}
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = data.get("code") if isinstance(data.get("code"), str) and data.get("code") else error.get("code")
    message = data.get("message") if isinstance(data.get("message"), str) else error.get("message")
    details = data.get("details") if isinstance(data.get("details"), dict) else error.get("details")
    reason = details.get("reason") if isinstance(details, dict) and isinstance(details.get("reason"), str) else None
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        code = f"http_{int(status)}"
    return Refusal(int(status), code, message if isinstance(message, str) else "", reason)


_DEGRADE_BY_CODE: Mapping[str, DegradedReason] = {
    "auth_required": DegradedReason.AUTH_REQUIRED,
    "login_link_invalid": DegradedReason.AUTH_REQUIRED,
    "login_link_malformed": DegradedReason.AUTH_REQUIRED,
    "session_expired": DegradedReason.SESSION_EXPIRED,
    "request_forbidden_origin": DegradedReason.ACCESS_REFUSED,
    "forbidden": DegradedReason.ACCESS_REFUSED,
    "org_membership_required": DegradedReason.ACCESS_REFUSED,
    "desktop_required": DegradedReason.ACCESS_REFUSED,
    "assistant_authority_mismatch": DegradedReason.ACCESS_REFUSED,
    "identity_unavailable": DegradedReason.SYMPHONIA_ERROR,
    "maestro_session_limit": DegradedReason.SYMPHONIA_ERROR,
    "maestro_protocol_unsupported": DegradedReason.PROTOCOL_MISMATCH,
    "maestro_session_invalid": DegradedReason.PROTOCOL_MISMATCH,
    "maestro_manifest_invalid": DegradedReason.PROTOCOL_MISMATCH,
    "maestro_echo_missing": DegradedReason.PROTOCOL_MISMATCH,
    "maestro_wire_invalid": DegradedReason.PROTOCOL_MISMATCH,
    "maestro_pa_unavailable": DegradedReason.PA_UNAVAILABLE,
    "conversation_central_required": DegradedReason.PA_UNAVAILABLE,
}


def classify_refusal(refusal: Refusal) -> tuple[RefusalReaction, DegradedReason | None]:
    """Réaction du client à un refus (table du § 10 du contrat Symphonia, colonne « Client reaction »)."""

    code = refusal.code
    if code == "forbidden" and refusal.reason == "unclassified_route":
        return RefusalReaction.DEGRADE, DegradedReason.PROTOCOL_MISMATCH  # serveur sans routes Maestro
    if code in ("maestro_session_not_found", "maestro_session_expired"):
        return RefusalReaction.REREGISTER, None
    if code == "turn_not_found":
        return RefusalReaction.TURN_LOST, None
    if code in ("maestro_action_not_found", "maestro_action_already_settled", "maestro_action_result_invalid"):
        return RefusalReaction.IGNORE, None
    if code in _DEGRADE_BY_CODE:
        return RefusalReaction.DEGRADE, _DEGRADE_BY_CODE[code]
    if refusal.status in (502, 503, 504):
        return RefusalReaction.DEGRADE, DegradedReason.SYMPHONIA_UNREACHABLE
    return RefusalReaction.DEGRADE, DegradedReason.SYMPHONIA_ERROR


# ---------------------------------------------------------------------- outils de validation


def _aware(value: object, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise WireError(f"{name} must be a timezone-aware datetime")
    return value


def parse_instant(value: object, name: str) -> datetime:
    """Instant ISO 8601 UTC du fil (`…Z`, fractions de seconde permises)."""

    if not isinstance(value, str) or not value.endswith("Z"):
        raise WireError(f"{name} must be an ISO 8601 UTC instant ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise WireError(f"{name} is not an ISO 8601 instant") from exc
    return parsed.astimezone(timezone.utc)


def format_instant(value: datetime) -> str:
    return _aware(value, "instant").astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _object(payload: object, name: str, *, allowed: frozenset[str] | None = None,
            required: frozenset[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise WireError(f"{name} must be a JSON object")
    missing = required - set(payload)
    if missing:
        raise WireError(f"{name} lacks {', '.join(sorted(missing))}")
    if allowed is not None:
        unknown = set(payload) - allowed
        if unknown:
            raise WireError(f"unexpected {name} fields: {', '.join(sorted(map(str, unknown)))}")
    return payload


def _text(value: object, name: str, limit: int, *, minimum: int = 1) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= limit:
        raise WireError(f"{name} must be a string of {minimum} to {limit} characters")
    return value


def _match(value: object, name: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise WireError(f"{name} is malformed")
    return value


def _int(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise WireError(f"{name} must be an integer from {low} to {high}")
    return value


def _json_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _bounded_json(value: object, name: str, limit: int) -> None:
    try:
        size = _json_size(value)
    except (TypeError, ValueError) as exc:
        raise WireError(f"{name} must be JSON") from exc
    if size > limit:
        raise WireError(f"{name} exceeds {limit} bytes")


def _bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise WireError(f"{name} must be a boolean")
    return value


# ---------------------------------------------------------------------- enregistrement de session (PM-D3)


class Platform(StrEnum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"


class SideEffect(StrEnum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    #: Contrat C3 de maestro-hands-welcome-open-pages (décision Humain D4) : réversible, sans donnée de la personne,
    #: n'agit que sur l'ordinateur où tourne Maestro. Symphonia ne l'accepte que pour une table fermée de noms
    #: (`barehands`) ; Jarvis ne l'annonce que pour la capacité `barehands` (`symphonia_capabilities.py`).
    LOCAL_CONTROL = "local_control"
    #: Tâche maestro-brains-v1, Slice 05 (contrat Symphonia `maestro-interface.md` § 8.4/§ 8.7) : un changement réversible
    #: de ce que l'écran de Maestro présente (scène, Boards, surfaces), validé par Maestro contre son état frais. Admis par
    #: Symphonia pour les seuls noms de `UI_CAPABILITIES`, sous cette classe-là exactement.
    UI_PRESENTATION = "ui_presentation"


#: La table fermée des capacités d'interface (contrat Symphonia `contracts.UI_CAPABILITIES`) : nom -> SA classe d'effet.
#: Seul le run de l'UI Brain de Symphonia les appelle ; Jarvis les annonce quand sa scène est branchée
#: (`jarvis/runtime/maestro_ui_capabilities.py`).
UI_CAPABILITIES: Mapping[str, SideEffect] = {
    "ui_perceive": SideEffect.READ,
    "ui_inspect": SideEffect.READ,
    "ui_prefabs": SideEffect.READ,
    "ui_present": SideEffect.UI_PRESENTATION,
    "ui_arrange": SideEffect.UI_PRESENTATION,
    "ui_focus": SideEffect.UI_PRESENTATION,
    "ui_surface": SideEffect.UI_PRESENTATION,
}


@dataclass(frozen=True, slots=True)
class ClientIdentity:
    name: str
    version: str
    instance_id: str
    platform: Platform

    _FIELDS = frozenset({"name", "version", "instance_id", "platform"})

    def __post_init__(self) -> None:
        _match(self.name, "client.name", _CLIENT_NAME)
        _text(self.version, "client.version", 32)
        if not self.version.isprintable():
            raise WireError("client.version must be printable")
        _match(self.instance_id, "client.instance_id", _INSTANCE_ID)
        if not isinstance(self.platform, Platform):
            raise WireError("client.platform must be a Platform")

    def to_payload(self) -> dict[str, Any]:
        return {"name": self.name, "version": self.version, "instance_id": self.instance_id,
                "platform": self.platform.value}

    @classmethod
    def from_payload(cls, payload: object) -> ClientIdentity:
        data = _object(payload, "client", allowed=cls._FIELDS, required=cls._FIELDS)
        try:
            platform = Platform(data["platform"])
        except ValueError as exc:
            raise WireError("client.platform must be windows, macos or linux") from exc
        return cls(data["name"], data["version"], data["instance_id"], platform)


@dataclass(frozen=True, slots=True)
class CapabilityDescriptor:
    """Une entrée du Maestro Capability Manifest ; le PA la voit comme l'outil `maestro.<name>`."""

    name: str
    title: str
    description: str
    side_effect: SideEffect
    input_schema: Mapping[str, Any]
    output_example: Any
    timeout_seconds: int = DEFAULT_CAPABILITY_TIMEOUT_S

    _REQUIRED = frozenset({"name", "title", "description", "side_effect", "input_schema", "output_example"})
    _ALLOWED = _REQUIRED | {"timeout_seconds"}

    def __post_init__(self) -> None:
        _match(self.name, "capability.name", _CAPABILITY_NAME)
        _text(self.title, "capability.title", MAX_TITLE_CHARS)
        _text(self.description, "capability.description", MAX_DESCRIPTION_CHARS)
        if not isinstance(self.side_effect, SideEffect):
            raise WireError("capability.side_effect must be a SideEffect")
        if not isinstance(self.input_schema, Mapping) or self.input_schema.get("type") != "object":
            raise WireError("capability.input_schema must be a JSON Schema object with type 'object'")
        _bounded_json(dict(self.input_schema), "capability.input_schema", MAX_SCHEMA_BYTES)
        _bounded_json(self.output_example, "capability.output_example", MAX_OUTPUT_EXAMPLE_BYTES)
        _int(self.timeout_seconds, "capability.timeout_seconds", 1, MAX_CAPABILITY_TIMEOUT_S)

    @property
    def tool_name(self) -> str:
        return f"{INTERFACE}.{self.name}"

    def to_payload(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description,
                "side_effect": self.side_effect.value, "input_schema": dict(self.input_schema),
                "output_example": self.output_example, "timeout_seconds": self.timeout_seconds}

    @classmethod
    def from_payload(cls, payload: object) -> CapabilityDescriptor:
        data = _object(payload, "capability", allowed=cls._ALLOWED, required=cls._REQUIRED)
        try:
            side_effect = SideEffect(data["side_effect"])
        except ValueError as exc:
            raise WireError("capability.side_effect must be read, write, destructive, local_control or "
                            "ui_presentation") from exc
        return cls(data["name"], data["title"], data["description"], side_effect, data["input_schema"],
                   data["output_example"], data.get("timeout_seconds", DEFAULT_CAPABILITY_TIMEOUT_S))


@dataclass(frozen=True, slots=True)
class SessionRegistration:
    """Corps de `POST /api/maestro/sessions` (objet fermé)."""

    client: ClientIdentity
    lease_seconds: int = DEFAULT_LEASE_S
    capabilities: tuple[CapabilityDescriptor, ...] = ()
    interface: str = INTERFACE

    _FIELDS = frozenset({"interface", "client", "lease_seconds", "capabilities"})

    def __post_init__(self) -> None:
        if self.interface != INTERFACE:
            raise WireError(f"interface must be {INTERFACE!r}")
        if not isinstance(self.client, ClientIdentity):
            raise WireError("client must be a ClientIdentity")
        _int(self.lease_seconds, "lease_seconds", MIN_LEASE_S, MAX_LEASE_S)
        if not isinstance(self.capabilities, tuple) or len(self.capabilities) > MAX_CAPABILITIES:
            raise WireError(f"capabilities must be a tuple of at most {MAX_CAPABILITIES} descriptors")
        names = [capability.name for capability in self.capabilities]
        if len(set(names)) != len(names):
            raise WireError("capability names must be unique")

    def to_payload(self) -> dict[str, Any]:
        return {"interface": self.interface, "client": self.client.to_payload(), "lease_seconds": self.lease_seconds,
                "capabilities": [capability.to_payload() for capability in self.capabilities]}

    @classmethod
    def from_payload(cls, payload: object) -> SessionRegistration:
        data = _object(payload, "registration", allowed=cls._FIELDS, required=cls._FIELDS)
        if not isinstance(data["capabilities"], list):
            raise WireError("capabilities must be a list")
        return cls(ClientIdentity.from_payload(data["client"]), data["lease_seconds"],
                   tuple(CapabilityDescriptor.from_payload(item) for item in data["capabilities"]), data["interface"])


@dataclass(frozen=True, slots=True)
class RefusedCapability:
    name: str
    code: str
    message: str

    def __post_init__(self) -> None:
        _text(self.name, "refused.name", 48)
        _match(self.code, "refused.code", _CODE)
        _text(self.message, "refused.message", 600, minimum=0)

    def to_payload(self) -> dict[str, Any]:
        return {"name": self.name, "code": self.code, "message": self.message}

    @classmethod
    def from_payload(cls, payload: object) -> RefusedCapability:
        data = _object(payload, "refused capability", required=frozenset({"name", "code", "message"}))
        return cls(data["name"], data["code"], data["message"])


@dataclass(frozen=True, slots=True)
class MaestroSession:
    session_id: str
    state: str
    lease_seconds: int
    lease_expires_at: datetime
    created_at: datetime
    capabilities: tuple[str, ...] = ()
    refused_capabilities: tuple[RefusedCapability, ...] = ()
    replaced_session_id: str | None = None
    interface: str = INTERFACE

    _REQUIRED = frozenset({"session_id", "interface", "state", "lease_seconds", "lease_expires_at", "created_at",
                           "capabilities", "refused_capabilities"})

    def __post_init__(self) -> None:
        _match(self.session_id, "session.session_id", _OPAQUE_ID)
        if self.interface != INTERFACE:
            raise WireError(f"session.interface must be {INTERFACE!r}")
        _text(self.state, "session.state", 32)
        _int(self.lease_seconds, "session.lease_seconds", MIN_LEASE_S, MAX_LEASE_S)
        _aware(self.lease_expires_at, "session.lease_expires_at")
        _aware(self.created_at, "session.created_at")
        for name in self.capabilities:
            _match(name, "session.capabilities[]", _CAPABILITY_NAME)
        if self.replaced_session_id is not None:
            _match(self.replaced_session_id, "session.replaced_session_id", _OPAQUE_ID)

    def to_payload(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "interface": self.interface, "state": self.state,
                "lease_seconds": self.lease_seconds, "lease_expires_at": format_instant(self.lease_expires_at),
                "created_at": format_instant(self.created_at), "capabilities": list(self.capabilities),
                "refused_capabilities": [item.to_payload() for item in self.refused_capabilities],
                "replaced_session_id": self.replaced_session_id}

    @classmethod
    def from_payload(cls, payload: object) -> MaestroSession:
        data = _object(payload, "session", required=cls._REQUIRED)
        if not isinstance(data["capabilities"], list) or not isinstance(data["refused_capabilities"], list):
            raise WireError("session capabilities and refused_capabilities must be lists")
        return cls(data["session_id"], data["state"], data["lease_seconds"],
                   parse_instant(data["lease_expires_at"], "session.lease_expires_at"),
                   parse_instant(data["created_at"], "session.created_at"), tuple(data["capabilities"]),
                   tuple(RefusedCapability.from_payload(item) for item in data["refused_capabilities"]),
                   data.get("replaced_session_id"), data["interface"])


@dataclass(frozen=True, slots=True)
class AssistantIdentity:
    """Le PA que Symphonia a résolu pour cette personne : ce que Jarvis affiche et peut nommer."""

    agent_id: str
    display_name: str
    maestro_module: str

    def __post_init__(self) -> None:
        _text(self.agent_id, "assistant.agent_id", 128)
        _text(self.display_name, "assistant.display_name", 120)
        if self.maestro_module not in ("enabled", "not_enabled"):
            raise WireError("assistant.maestro_module must be 'enabled' or 'not_enabled'")

    def to_payload(self) -> dict[str, Any]:
        return {"agent_id": self.agent_id, "display_name": self.display_name, "maestro_module": self.maestro_module}

    @classmethod
    def from_payload(cls, payload: object) -> AssistantIdentity:
        data = _object(payload, "assistant", required=frozenset({"agent_id", "display_name", "maestro_module"}))
        return cls(data["agent_id"], data["display_name"], data["maestro_module"])


#: Le contexte d'ouverture que Symphonia remet à l'enregistrement quand Speech est lié (`docs/concepts/maestro-brains.md`
#: § 14 côté Symphonia ; tâche `maestro-speech-owns-voice`, Slice 11). Miroir de `app/AgentFactory/maestro/voice_recap.py`.
VOICE_CONTEXT_SCHEMA = "maestro.voice_context.v1"
#: Le texte est borné en OCTETS UTF-8 (le briefing de la voix l'est aussi : les accents comptent double).
MAX_VOICE_CONTEXT_BYTES = 2000
MAX_VOICE_CONTEXT_NOTES = 8
_NOTE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_RECAP_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")


@dataclass(frozen=True, slots=True)
class VoiceRecap:
    """Le `voice_context` d'une réponse d'enregistrement : ce que la voix doit savoir pour accueillir, déjà rédigé."""

    generated_at: str
    text: str
    note_ids: tuple[str, ...] = ()
    raised_note_ids: tuple[str, ...] = ()
    schema: str = VOICE_CONTEXT_SCHEMA

    def __post_init__(self) -> None:
        if self.schema != VOICE_CONTEXT_SCHEMA:
            raise WireError(f"voice_context.schema must be {VOICE_CONTEXT_SCHEMA}")
        if not isinstance(self.generated_at, str) or not _RECAP_INSTANT.fullmatch(self.generated_at):
            raise WireError("voice_context.generated_at must be a UTC ISO 8601 instant ending in Z")
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text.encode("utf-8")) > MAX_VOICE_CONTEXT_BYTES:
            raise WireError(f"voice_context.text must be 1 to {MAX_VOICE_CONTEXT_BYTES} bytes")
        for name in ("note_ids", "raised_note_ids"):
            ids = getattr(self, name)
            if (not isinstance(ids, tuple) or len(ids) > MAX_VOICE_CONTEXT_NOTES or len(set(ids)) != len(ids)
                    or any(not isinstance(i, str) or not _NOTE_ID.fullmatch(i) for i in ids)):
                raise WireError(f"voice_context.{name} must be up to {MAX_VOICE_CONTEXT_NOTES} distinct note ids")
        if not set(self.raised_note_ids) <= set(self.note_ids):
            raise WireError("voice_context.raised_note_ids must be a subset of note_ids")

    def to_payload(self) -> dict[str, Any]:
        return {"schema": self.schema, "generated_at": self.generated_at, "text": self.text,
                "note_ids": list(self.note_ids), "raised_note_ids": list(self.raised_note_ids)}

    @classmethod
    def from_payload(cls, payload: object) -> VoiceRecap:
        keys = frozenset({"schema", "generated_at", "text", "note_ids", "raised_note_ids"})
        data = _object(payload, "voice_context", allowed=keys, required=keys)
        for name in ("note_ids", "raised_note_ids"):
            if not isinstance(data[name], list):
                raise WireError(f"voice_context.{name} must be a list")
        return cls(data["generated_at"], data["text"], tuple(data["note_ids"]), tuple(data["raised_note_ids"]),
                   data["schema"])


@dataclass(frozen=True, slots=True)
class RegistrationResponse:
    session: MaestroSession
    assistant: AssistantIdentity
    protocol_version: int = PROTOCOL_VERSION
    #: Seulement quand Speech est lié ; `None` sinon (réponse identique à l'ancienne) ou si le contexte est refusé.
    voice_context: VoiceRecap | None = None
    #: Pourquoi un `voice_context` reçu a été écarté (un recap illisible coûte l'accueil informé, jamais la connexion).
    voice_context_rejected: str | None = None

    def __post_init__(self) -> None:
        if self.protocol_version != PROTOCOL_VERSION or type(self.protocol_version) is not int:
            raise WireError(f"protocol_version {self.protocol_version!r} is not {PROTOCOL_VERSION}",
                            "maestro_protocol_unsupported")

    def to_payload(self) -> dict[str, Any]:
        payload = {"ok": True, "protocol_version": self.protocol_version, "session": self.session.to_payload(),
                   "assistant": self.assistant.to_payload()}
        if self.voice_context is not None:
            payload["voice_context"] = self.voice_context.to_payload()
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> RegistrationResponse:
        data = _object(payload, "registration response",
                       required=frozenset({"ok", "protocol_version", "session", "assistant"}))
        if data["ok"] is not True:
            raise WireError("registration response is not ok")
        recap, rejected = None, None
        if data.get("voice_context") is not None:
            try:
                recap = VoiceRecap.from_payload(data["voice_context"])
            except WireError as exc:
                rejected = str(exc)[:200]
        return cls(MaestroSession.from_payload(data["session"]), AssistantIdentity.from_payload(data["assistant"]),
                   data["protocol_version"], recap, rejected)


# ---------------------------------------------------------------------- canal d'actions (Slice 04)


class ActionStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class ActionRequest:
    action_id: str
    capability: str
    arguments: Mapping[str, Any]
    deadline: datetime
    issued_at: datetime | None = None
    turn_id: str | None = None

    def __post_init__(self) -> None:
        _match(self.action_id, "action.action_id", _OPAQUE_ID)
        _match(self.capability, "action.capability", _CAPABILITY_NAME)
        if not isinstance(self.arguments, Mapping):
            raise WireError("action.arguments must be a JSON object")
        _bounded_json(dict(self.arguments), "action.arguments", MAX_ARGUMENTS_BYTES)
        _aware(self.deadline, "action.deadline")
        if self.issued_at is not None:
            _aware(self.issued_at, "action.issued_at")
        if self.turn_id is not None:
            _text(self.turn_id, "action.turn_id", 128)

    def expired(self, now: datetime) -> bool:
        """Échéance passée : le client ne commence jamais l'action (le serveur l'a déjà soldée `timeout`)."""

        return now >= self.deadline

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"action_id": self.action_id, "capability": self.capability,
                                   "arguments": dict(self.arguments), "deadline": format_instant(self.deadline)}
        if self.issued_at is not None:
            payload["issued_at"] = format_instant(self.issued_at)
        if self.turn_id is not None:
            payload["turn_id"] = self.turn_id
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> ActionRequest:
        data = _object(payload, "action", required=frozenset({"action_id", "capability", "arguments", "deadline"}))
        issued = data.get("issued_at")
        return cls(data["action_id"], data["capability"], data["arguments"],
                   parse_instant(data["deadline"], "action.deadline"),
                   None if issued is None else parse_instant(issued, "action.issued_at"), data.get("turn_id"))


#: Annonce : ce que le PA dit sans qu'on le lui demande (contrat Symphonia § 6.5).
_ANNOUNCEMENT_ID = re.compile(r"mann_[0-9a-f]{32}")
MAX_ANNOUNCEMENT_CHARS = 4000
#: Le genre historique. Un genre inconnu se dit de la même façon (§ 6.5) : il n'est jamais refusé.
ANNOUNCEMENT_KIND_MISSION_REPORT = "delegated_mission_report"
#: Une attention que la personne a réglée À L'ÉCRAN (question du dock répondue ou écartée, approbation décidée) :
#: annoncée avec `interrupt: true` (Slice 13 agent-delegation-module-v1, contrat Symphonia § 6.5). `content` est un fait
#: pour le modèle vocal, jamais une phrase à lire.
ANNOUNCEMENT_KIND_ATTENTION_SETTLED = "attention_settled"
#: Une question du grill du Board vient d'être posée à la personne (Slice 15 agent-delegation-module-v1, contrat Symphonia
#: § 6.5.2) : jamais interruptive, jamais lue telle quelle ; `content` est la question en faits (choix, recommandation),
#: que GPT-Live pose avec ses mots quand il a fini sa phrase (`docs/symphonia-assistant-mode.md` § 7 quater).
ANNOUNCEMENT_KIND_QUESTION_OPENED = "question_opened"
#: Ce qu'une annonce interruptive a réglé (`source.kind`) ; un genre inconnu est gardé tel quel (champ informatif).
ANNOUNCEMENT_SOURCE_KINDS = frozenset({"question", "approval"})


@dataclass(frozen=True, slots=True)
class AnnouncementSource:
    """`source` d'une annonce (objet fermé, additif) : l'attention réglée, `{kind, id}`."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        _match(self.kind, "announcement.source.kind", _CODE)
        _text(self.id, "announcement.source.id", 160)

    def to_payload(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id}

    @classmethod
    def from_payload(cls, payload: object) -> AnnouncementSource:
        data = _object(payload, "announcement.source", allowed=frozenset({"kind", "id"}),
                       required=frozenset({"kind", "id"}))
        return cls(data["kind"], data["id"])


@dataclass(frozen=True, slots=True)
class Announcement:
    """Une annonce remise par le long-poll (objet fermé, § 6.5) : au plus une fois, à dire comme une réponse de tour.

    `created_at` est gardé tel que servi (millisecondes comprises), après validation : l'aller-retour reste exact.

    `interrupt` et `source` (additifs, optionnels ; absents = la forme d'avant, à l'octet) : `interrupt: true` = la
    personne vient de régler à l'écran ce dont Maestro parle peut-être ; Maestro s'interrompt pour en prendre acte
    (`docs/symphonia-assistant-mode.md` § 7 ter). Seule la valeur `true` est servie ; `false` explicite est lu comme
    l'absence.
    """

    announcement_id: str
    kind: str
    content: str
    created_at: str
    turn_id: str | None = None
    agent_run_id: str | None = None
    interrupt: bool = False
    source: AnnouncementSource | None = None

    def __post_init__(self) -> None:
        _match(self.announcement_id, "announcement.announcement_id", _ANNOUNCEMENT_ID)
        _match(self.kind, "announcement.kind", _CODE)
        _text(self.content, "announcement.content", MAX_ANNOUNCEMENT_CHARS)
        parse_instant(self.created_at, "announcement.created_at")
        if self.turn_id is not None:
            _text(self.turn_id, "announcement.turn_id", 128)
        if self.agent_run_id is not None:
            _text(self.agent_run_id, "announcement.agent_run_id", 160)
        if type(self.interrupt) is not bool:
            raise WireError("announcement.interrupt must be a boolean")
        if self.source is not None and not isinstance(self.source, AnnouncementSource):
            raise WireError("announcement.source must be an object")

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"announcement_id": self.announcement_id, "kind": self.kind,
                                   "content": self.content, "created_at": self.created_at}
        if self.turn_id is not None:
            payload["turn_id"] = self.turn_id
        if self.agent_run_id is not None:
            payload["agent_run_id"] = self.agent_run_id
        if self.interrupt:
            payload["interrupt"] = True
        if self.source is not None:
            payload["source"] = self.source.to_payload()
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> Announcement:
        data = _object(payload, "announcement",
                       allowed=frozenset({"announcement_id", "kind", "content", "created_at", "turn_id",
                                          "agent_run_id", "interrupt", "source"}),
                       required=frozenset({"announcement_id", "kind", "content", "created_at"}))
        source = data.get("source")
        return cls(data["announcement_id"], data["kind"], data["content"], data["created_at"],
                   data.get("turn_id"), data.get("agent_run_id"), data.get("interrupt", False),
                   None if source is None else AnnouncementSource.from_payload(source))


@dataclass(frozen=True, slots=True)
class ActionsPoll:
    """Réponse du long-poll `GET …/actions?wait=` : renouvelle le bail, remet les actions (au plus une fois).

    `announcements` (§ 6.5, additive, protocole 1 inchangé) : la clé est ABSENTE quand il n'y en a pas, jamais `[]`.
    Une annonce hors forme est écartée seule (`rejected_announcements`) : elle ne coûte ni le long-poll ni la
    connexion — seulement sa parole, comme une réponse perdue (le serveur garde la ligne de conversation).

    `publications` (maestro-brains-v1, Slice 03) : les annonces de genre `speech_publication`, lues par
    `maestro_brains.SpeechAnnouncement` (objet fermé, avec `publication`) au lieu d'être rejetées ; jamais rangées
    dans `announcements`, qui reste la voie historique de la prose (`delegated_mission_report`).
    """

    session_id: str
    state: str
    lease_expires_at: datetime
    actions: tuple[ActionRequest, ...] = ()
    announcements: tuple[Announcement, ...] = ()
    rejected_announcements: int = 0
    publications: tuple[Any, ...] = ()  # `maestro_brains.SpeechAnnouncement` (import circulaire évité)

    def __post_init__(self) -> None:
        _match(self.session_id, "poll.session_id", _OPAQUE_ID)
        _text(self.state, "poll.state", 32)
        _aware(self.lease_expires_at, "poll.lease_expires_at")

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": True, "session_id": self.session_id, "state": self.state,
                                   "lease_expires_at": format_instant(self.lease_expires_at),
                                   "actions": [action.to_payload() for action in self.actions]}
        if self.announcements:
            payload["announcements"] = [item.to_payload() for item in self.announcements]
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> ActionsPoll:
        data = _object(payload, "actions poll",
                       required=frozenset({"ok", "session_id", "state", "lease_expires_at", "actions"}))
        if data["ok"] is not True or not isinstance(data["actions"], list):
            raise WireError("actions poll must be ok with an actions list")
        # Import local : `maestro_brains` lit ses instants et ses erreurs ici (sens unique au chargement).
        from jarvis.domain.maestro_brains import SpeechAnnouncement, is_speech_announcement

        raw = data.get("announcements")
        announcements: list[Announcement] = []
        publications: list[SpeechAnnouncement] = []
        rejected = 0
        for item in raw if isinstance(raw, list) else ():
            try:
                if is_speech_announcement(item):
                    publications.append(SpeechAnnouncement.from_payload(item))
                else:
                    announcements.append(Announcement.from_payload(item))
            except WireError:
                rejected += 1
        if raw is not None and not isinstance(raw, list):
            rejected += 1
        return cls(data["session_id"], data["state"], parse_instant(data["lease_expires_at"], "poll.lease_expires_at"),
                   tuple(ActionRequest.from_payload(item) for item in data["actions"]), tuple(announcements), rejected,
                   tuple(publications))


@dataclass(frozen=True, slots=True)
class ActionError:
    code: str
    message: str

    def __post_init__(self) -> None:
        _match(self.code, "error.code", _CODE)
        _text(self.message, "error.message", 600, minimum=0)

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}

    @classmethod
    def from_payload(cls, payload: object) -> ActionError:
        fields = frozenset({"code", "message"})
        data = _object(payload, "error", allowed=fields, required=fields)
        return cls(data["code"], data["message"])


@dataclass(frozen=True, slots=True)
class ActionResult:
    """Corps de `POST …/actions/<action_id>/result` (objet fermé) : `ok` porte `result`, le reste porte `error`."""

    status: ActionStatus
    result: Any = None
    error: ActionError | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, ActionStatus):
            raise WireError("status must be an ActionStatus")
        if self.status is ActionStatus.OK:
            if self.error is not None:
                raise WireError("an ok result carries no error")
            _bounded_json(self.result, "result", MAX_RESULT_BYTES)
        elif not isinstance(self.error, ActionError) or self.result is not None:
            raise WireError("a non-ok result carries an error and no result")

    def to_payload(self) -> dict[str, Any]:
        if self.status is ActionStatus.OK:
            return {"status": self.status.value, "result": self.result}
        return {"status": self.status.value, "error": self.error.to_payload()}  # type: ignore[union-attr]

    @classmethod
    def from_payload(cls, payload: object) -> ActionResult:
        data = _object(payload, "action result", allowed=frozenset({"status", "result", "error"}),
                       required=frozenset({"status"}))
        try:
            status = ActionStatus(data["status"])
        except ValueError as exc:
            raise WireError("status must be ok, error, denied, unavailable or timeout") from exc
        if status is ActionStatus.OK:
            if "result" not in data or "error" in data:
                raise WireError("an ok result carries result and no error")
            return cls(status, data["result"])
        if "result" in data:
            raise WireError("a non-ok result carries no result")
        return cls(status, None, ActionError.from_payload(data.get("error")))


# ---------------------------------------------------------------------- tour (PM-D1)


def client_request_id(correlation_id: str) -> str:
    """Clé d'idempotence d'un tour Jarvis : `jarvis:<correlation_id>`."""

    key = f"{CLIENT_REQUEST_PREFIX}{correlation_id}"
    if not correlation_id or len(key) > MAX_CLIENT_REQUEST_ID_CHARS or not key.isprintable():
        raise WireError("correlation_id does not make a client_request_id")
    return key


# ---------------------------------------------------------------------- accueil de lancement (C2, C6)
# Tâche maestro-hands-welcome-open-pages, Slice 03 (`docs/symphonia-assistant-mode.md` §§ 5.9 et 9.5). Le tour
# d'accueil est la route de tour existante avec `kind: "greeting"` (champ additif, contrat Symphonia C2) : un message
# vide, la clé d'idempotence `jarvis:greeting:<launch_id>`. Le `launch_id` nomme UN lancement de Maestro : le lanceur le
# tire et le passe à chaque enfant (`JARVIS_LAUNCH_ID`), Core en tire un pour son processus s'il n'en reçoit pas.

#: Genre d'un tour (`kind`) : absent = `message`, le tour d'avant ; `greeting` = l'accueil de lancement.
TURN_KIND_MESSAGE = "message"
TURN_KIND_GREETING = "greeting"
TURN_KINDS = frozenset({TURN_KIND_MESSAGE, TURN_KIND_GREETING})
#: Variable posée par le lanceur dans l'environnement de chaque enfant (Core, Control Center, Voix).
LAUNCH_ID_ENV = "JARVIS_LAUNCH_ID"
LAUNCH_ID_PREFIX = "jvl_"
_LAUNCH_ID = re.compile(r"jvl_[0-9a-f]{16}")
#: Corrélation Core d'un tour d'accueil : `greeting:<launch_id>`, donc `client_request_id` = `jarvis:greeting:<launch_id>`
#: par la règle de toujours (`client_request_id`). Un tour `source = system` portant cette corrélation est l'accueil.
GREETING_CORRELATION_PREFIX = "greeting:"


def new_launch_id() -> str:
    """Un `launch_id` neuf : `jvl_` + 16 hexadécimaux (aléa du système)."""

    return LAUNCH_ID_PREFIX + secrets.token_hex(8)


def parse_launch_id(value: object) -> str:
    """Le `launch_id` tel quel s'il a la forme `jvl_` + 16 hexadécimaux minuscules ; sinon `WireError`."""

    if not isinstance(value, str) or not _LAUNCH_ID.fullmatch(value):
        raise WireError("launch_id must be jvl_ followed by 16 lowercase hexadecimal digits", "launch_id_invalid")
    return value


def greeting_correlation_id(launch_id: str) -> str:
    """La corrélation Core du tour d'accueil de ce lancement : `greeting:<launch_id>`."""

    return GREETING_CORRELATION_PREFIX + parse_launch_id(launch_id)


def greeting_launch_id(correlation_id: object) -> str | None:
    """Le `launch_id` d'une corrélation d'accueil, ou `None` pour tout autre tour (forme exacte exigée)."""

    if not isinstance(correlation_id, str) or not correlation_id.startswith(GREETING_CORRELATION_PREFIX):
        return None
    candidate = correlation_id[len(GREETING_CORRELATION_PREFIX):]
    return candidate if _LAUNCH_ID.fullmatch(candidate) else None


@dataclass(frozen=True, slots=True)
class TurnDispatch:
    """Corps de `POST /api/assistant/threads/main/messages` envoyé par Jarvis : jamais de `session_id`.

    `kind` (C2, additif) : `None` = champ absent, le tour d'avant (`message` non vide) ; `greeting` = l'accueil de
    lancement, `message` exactement vide et `client_request_id` = `jarvis:greeting:<launch_id>`. Un `kind: "message"`
    explicite est accepté et rendu tel quel (aller-retour exact).
    """

    message: str
    client_request_id: str
    maestro_session_id: str
    kind: str | None = None

    _FIELDS = frozenset({"message", "client_request_id", "maestro_session_id"})
    _ALLOWED = _FIELDS | {"kind"}

    def __post_init__(self) -> None:
        if self.kind is not None and self.kind not in TURN_KINDS:
            raise WireError("kind must be message or greeting", "turn_kind_unknown")
        if not isinstance(self.message, str):
            raise WireError("message must be a string")
        if (not isinstance(self.client_request_id, str) or not self.client_request_id.startswith(CLIENT_REQUEST_PREFIX)
                or len(self.client_request_id) > MAX_CLIENT_REQUEST_ID_CHARS):
            raise WireError("client_request_id must be jarvis:<correlation_id>")
        if self.is_greeting:
            if self.message != "":
                raise WireError("a greeting carries an empty message", "greeting_message_not_empty")
            if greeting_launch_id(self.client_request_id[len(CLIENT_REQUEST_PREFIX):]) is None:
                raise WireError("a greeting key must be jarvis:greeting:<launch_id>")
        elif not self.message.strip():
            raise WireError("message is required")
        _match(self.maestro_session_id, "maestro_session_id", _OPAQUE_ID)

    @property
    def is_greeting(self) -> bool:
        return self.kind == TURN_KIND_GREETING

    @classmethod
    def for_turn(cls, text: str, correlation_id: str, maestro_session_id: str) -> TurnDispatch:
        return cls(text, client_request_id(correlation_id), maestro_session_id)

    @classmethod
    def for_greeting(cls, launch_id: str, maestro_session_id: str) -> TurnDispatch:
        """Le tour d'accueil de ce lancement (C2) : `kind: "greeting"`, message vide."""

        return cls("", client_request_id(greeting_correlation_id(launch_id)), maestro_session_id, TURN_KIND_GREETING)

    def to_payload(self) -> dict[str, Any]:
        head: dict[str, Any] = {} if self.kind is None else {"kind": self.kind}
        return {**head, "message": self.message, "client_request_id": self.client_request_id,
                "maestro_session_id": self.maestro_session_id}

    @classmethod
    def from_payload(cls, payload: object) -> TurnDispatch:
        data = _object(payload, "turn dispatch", allowed=cls._ALLOWED, required=cls._FIELDS)
        return cls(data["message"], data["client_request_id"], data["maestro_session_id"], data.get("kind"))


@dataclass(frozen=True, slots=True)
class TurnDispatched:
    """Réponse de la dispatch, lue avec tolérance ; l'écho de `maestro_session_id` est OBLIGATOIRE."""

    turn_id: str
    conversation_id: str
    maestro_session_id: str
    pending: bool = True
    replayed: bool = False
    agent_id: str | None = None
    agent_run_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.turn_id, "turn_id", 128)
        _text(self.conversation_id, "session_id", 256)
        _match(self.maestro_session_id, "maestro_session_id", _OPAQUE_ID)
        _bool(self.pending, "pending")
        _bool(self.replayed, "replayed")

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": True, "pending": self.pending, "turn_id": self.turn_id,
                                   "session_id": self.conversation_id, "maestro_session_id": self.maestro_session_id}
        if self.replayed:
            payload["replayed"] = True
        for key in ("agent_id", "agent_run_id"):
            if getattr(self, key) is not None:
                payload[key] = getattr(self, key)
        return payload

    @classmethod
    def from_payload(cls, payload: object, *, expected_session_id: str | None = None) -> TurnDispatched:
        data = _object(payload, "turn dispatched", required=frozenset({"ok", "pending", "turn_id", "session_id"}))
        if data["ok"] is not True:
            raise WireError("turn dispatched is not ok")
        echo = data.get("maestro_session_id")
        if echo is None or (expected_session_id is not None and echo != expected_session_id):
            raise WireError("the server did not echo maestro_session_id: it does not speak the Maestro protocol",
                            "maestro_echo_missing")
        return cls(data["turn_id"], data["session_id"], echo, data["pending"], bool(data.get("replayed", False)),
                   data.get("agent_id"), data.get("agent_run_id"))


class TurnStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


#: Code du tour arrêté par une personne (`routes/assistant.ERROR_ASSISTANT_TURN_STOPPED`).
TURN_STOPPED_CODE = "assistant_turn_stopped"


#: Longueur gardée du libellé d'un point d'étape (une courte phrase).
PROGRESS_LABEL_MAX = 200


@dataclass(frozen=True, slots=True)
class TurnProgress:
    """Le point d'étape RÉEL d'un tour en cours (`progress` du sondage `pending`, Symphonia S6 / F5) : la phrase que le PA a
    écrite pour son action (ou le mot de l'hôte pour la ressource lue), jamais un appel de modèle. `seq` grandit à chaque
    nouvelle étape : la même n'est dite qu'une fois. Jamais bloquant : un `progress` illisible est ignoré (`parse`)."""

    seq: int
    label: str
    steps: int = 0

    @classmethod
    def parse(cls, value: object) -> TurnProgress | None:
        if not isinstance(value, dict):
            return None
        seq, label, steps = value.get("seq"), value.get("label"), value.get("steps", 0)
        if (isinstance(seq, bool) or not isinstance(seq, int) or seq < 0 or not isinstance(label, str)
                or isinstance(steps, bool) or not isinstance(steps, int)):
            return None
        label = " ".join(label.split())[:PROGRESS_LABEL_MAX]
        return cls(seq, label, max(0, steps)) if label else None

    def to_payload(self) -> dict[str, Any]:
        return {"seq": self.seq, "label": self.label, "steps": self.steps}


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """Le sondage `GET …/messages/<turn_id>` : Jarvis ne lit que `status`, `message.content`, `error.code/message`."""

    turn_id: str
    status: TurnStatus
    answer: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    #: Speech pour tout (Slice 02 côté Symphonia) : la voix de ce tour appartient à Speech ; le texte n'est que pour
    #: l'écran et l'historique, jamais une parole. Absent = `False` (un Symphonia d'avant, ou Speech non lié).
    speech_owned: bool = False
    #: Le point d'étape réel d'un tour `pending` (Slice 06, F5) ; absent = rien de nouveau à dire.
    progress: TurnProgress | None = None

    def __post_init__(self) -> None:
        _text(self.turn_id, "turn_id", 128)
        if not isinstance(self.speech_owned, bool):
            raise WireError("speech_owned must be a boolean")
        if not isinstance(self.status, TurnStatus):
            raise WireError("status must be a TurnStatus")
        if self.status is TurnStatus.DONE and not isinstance(self.answer, str):
            raise WireError("a done turn carries its answer text (possibly empty)")
        if self.status is TurnStatus.FAILED:
            _match(self.error_code, "error.code", _CODE)
        elif self.error_code is not None:
            raise WireError("only a failed turn carries an error")

    @property
    def failure(self) -> TurnFailure | None:
        if self.status is not TurnStatus.FAILED:
            return None
        return TurnFailure.TURN_STOPPED if self.error_code == TURN_STOPPED_CODE else TurnFailure.TURN_FAILED

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": True, "status": self.status.value, "turn_id": self.turn_id}
        if self.speech_owned:
            payload["speech_owned"] = True
        if self.progress is not None and self.status is TurnStatus.PENDING:
            payload["progress"] = self.progress.to_payload()
        if self.status is TurnStatus.DONE:
            payload["message"] = {"role": "assistant", "content": self.answer}
        if self.status is TurnStatus.FAILED:
            payload["error"] = {"code": self.error_code, "message": self.error_message or ""}
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> TurnOutcome:
        data = _object(payload, "turn outcome", required=frozenset({"ok", "status", "turn_id"}))
        if data["ok"] is not True:
            raise WireError("turn outcome is not ok")
        try:
            status = TurnStatus(data["status"])
        except ValueError as exc:
            raise WireError("status must be pending, done or failed") from exc
        owned = data.get("speech_owned", False)
        if not isinstance(owned, bool):
            raise WireError("speech_owned must be a boolean")
        if status is TurnStatus.DONE:
            message = _object(data.get("message"), "message", required=frozenset({"content"}))
            return cls(data["turn_id"], status, answer=message["content"], speech_owned=owned)
        if status is TurnStatus.FAILED:
            error = _object(data.get("error"), "error", required=frozenset({"code"}))
            message = error.get("message")
            return cls(data["turn_id"], status, error_code=error["code"],
                       error_message=message if isinstance(message, str) else None, speech_owned=owned)
        return cls(data["turn_id"], status, progress=TurnProgress.parse(data.get("progress")))


@dataclass(frozen=True, slots=True)
class TurnStop:
    """Corps de `POST /api/assistant/threads/main/stop` : Jarvis nomme toujours SON tour."""

    conversation_id: str
    turn_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.conversation_id, "session_id", 256)
        if self.turn_id is not None:
            _text(self.turn_id, "turn_id", 128)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"session_id": self.conversation_id}
        if self.turn_id is not None:
            payload["turn_id"] = self.turn_id
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> TurnStop:
        data = _object(payload, "turn stop", allowed=frozenset({"session_id", "turn_id"}),
                       required=frozenset({"session_id"}))
        return cls(data["session_id"], data.get("turn_id"))


# ---------------------------------------------------------------------- tour de parole (maestro-fluid-conversation S12)

#: `POST /api/maestro/sessions/<id>/utterances` : le tour de parole fini de la personne, tel quel, aux deux cerveaux.
UTTERANCES_SUFFIX = "/utterances"
MAX_UTTERANCE_ID_CHARS = 128
MAX_UTTERANCE_UTF8 = 32768
UTTERANCE_END_REASONS = frozenset({"quiet", "voice_answered", "session_closed"})
UTTERANCE_ID_PREFIX = "live:"
_UTTERANCE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_UTTERANCE_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")
UTTERANCE_TASK_STATES = frozenset({"started", "grouped", "replayed"})
UTTERANCE_SPEECH_STATES = frozenset({"woken", "grouped", "unbound"})


def _utterance_instant(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not _UTTERANCE_INSTANT.fullmatch(value):
        raise WireError(f"{name} must be a UTC ISO 8601 instant ending in Z", "utterance_instant")
    return parse_instant(value, name)


def utterance_id(session_id: str, number: int) -> str:
    """`live:<session>:<n>` : la clé d'idempotence d'un tour de parole (le même id renvoyé = rejeu, jamais un second tour)."""

    return f"{UTTERANCE_ID_PREFIX}{session_id}:{number}"


@dataclass(frozen=True, slots=True)
class UtteranceRequest:
    """Corps de `POST …/utterances` (README maestro-fluid-conversation § « Contrat Tour de parole »)."""

    utterance_id: str
    text: str
    started_at: str
    ended_at: str
    end_reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.utterance_id, str) or not _UTTERANCE_ID.fullmatch(self.utterance_id):
            raise WireError("utterance_id must be 1 to 128 characters of [A-Za-z0-9_.:-]", "utterance_id_invalid")
        if not isinstance(self.text, str) or not self.text.strip():
            raise WireError("text is required", "utterance_text_empty")
        if len(self.text.encode("utf-8")) > MAX_UTTERANCE_UTF8:
            raise WireError("text exceeds 32768 bytes", "utterance_too_long")
        if self.end_reason not in UTTERANCE_END_REASONS:
            raise WireError("end_reason must be quiet, voice_answered or session_closed", "utterance_end_reason")
        started = _utterance_instant(self.started_at, "started_at")
        if _utterance_instant(self.ended_at, "ended_at") < started:
            raise WireError("ended_at must not be before started_at", "utterance_instant")

    def to_payload(self) -> dict[str, Any]:
        return {"utterance_id": self.utterance_id, "text": self.text, "started_at": self.started_at,
                "ended_at": self.ended_at, "end_reason": self.end_reason}

    @classmethod
    def from_payload(cls, payload: object) -> UtteranceRequest:
        fields = frozenset({"utterance_id", "text", "started_at", "ended_at", "end_reason"})
        data = _object(payload, "utterance", allowed=fields, required=fields)
        return cls(data["utterance_id"], data["text"], data["started_at"], data["ended_at"], data["end_reason"])


@dataclass(frozen=True, slots=True)
class UtteranceAck:
    """Réponse `202` de Symphonia : `task` (`started|grouped|replayed`) et `speech` (`woken|grouped|unbound`), lus avec tolérance."""

    utterance_id: str
    replayed: bool = False
    task: str | None = None
    speech: str | None = None

    @classmethod
    def from_payload(cls, payload: object, *, expected_id: str) -> UtteranceAck:
        fields = frozenset({"utterance_id", "replayed", "task", "speech"})
        data = _object(payload, "utterance response", allowed=fields, required=fields)
        if data["utterance_id"] != expected_id:
            raise WireError("utterance_id echo differs", "utterance_echo_mismatch")
        replayed, task, speech = _bool(data["replayed"], "replayed"), data["task"], data["speech"]
        if task not in UTTERANCE_TASK_STATES:
            raise WireError("task must be started, grouped or replayed", "utterance_response_task")
        if speech not in UTTERANCE_SPEECH_STATES:
            raise WireError("speech must be woken, grouped or unbound", "utterance_response_speech")
        if replayed != (task == "replayed"):
            raise WireError("replayed and task=replayed go together", "utterance_response_task")
        return cls(expected_id, replayed, task, speech)


# ---------------------------------------------------------------------- état exposé (Core, Control Center, lanceur)


@dataclass(frozen=True, slots=True)
class AssistantConnectionStatus:
    """Le bloc `assistant` de Core `GET /v1/health`, relayé tel quel par `/api/status` et `launcher.json`.

    En mode local : `{"mode": "local"}` et rien d'autre. En mode Symphonia : l'état, la raison et la phrase d'une
    dégradation, les instants, l'origine (jamais un chemin, un jeton ni un cookie), la session et le PA.
    """

    mode: AssistantMode
    connection: ConnectionState | None = None
    reason: DegradedReason | None = None
    message: str | None = None
    since: datetime | None = None
    next_attempt_at: datetime | None = None
    attempts: int = 0
    symphonia_origin: str | None = None
    session_id: str | None = None
    pa_agent_id: str | None = None
    pa_display_name: str | None = None
    protocol_version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.mode, AssistantMode):
            raise WireError("mode must be an AssistantMode")
        if self.mode is AssistantMode.LOCAL:
            if any(value is not None for value in (self.connection, self.reason, self.symphonia_origin,
                                                   self.session_id)):
                raise WireError("local mode carries no connection facts")
            return
        if not isinstance(self.connection, ConnectionState):
            raise WireError("Symphonia mode carries a ConnectionState")
        if (self.connection is ConnectionState.DEGRADED) != (self.reason is not None):
            raise WireError("a reason is present exactly when the connection is degraded")
        if self.reason is not None and not isinstance(self.reason, DegradedReason):
            raise WireError("reason must be a DegradedReason")
        try:
            normalized = normalize_symphonia_origin(self.symphonia_origin)
        except AssistantModeError as exc:
            raise WireError(f"symphonia_origin is refused ({exc.code})") from exc
        if self.symphonia_origin != normalized:
            raise WireError("symphonia_origin must be a normalized origin")
        _int(self.attempts, "attempts", 0, 1_000_000)
        if self.connection is ConnectionState.READY and (self.session_id is None or self.pa_display_name is None):
            raise WireError("a ready connection names its session and its assistant")
        for name in ("since", "next_attempt_at"):
            value = getattr(self, name)
            if value is not None:
                _aware(value, name)

    def to_payload(self) -> dict[str, Any]:
        if self.mode is AssistantMode.LOCAL:
            return {"mode": AssistantMode.LOCAL.value}
        return {
            "mode": self.mode.value,
            "connection": self.connection.value,  # type: ignore[union-attr]
            "reason": None if self.reason is None else self.reason.value,
            "message": self.message,
            "since": None if self.since is None else format_instant(self.since),
            "next_attempt_at": None if self.next_attempt_at is None else format_instant(self.next_attempt_at),
            "attempts": self.attempts,
            "symphonia_origin": self.symphonia_origin,
            "session_id": self.session_id,
            "pa": None if self.pa_agent_id is None else {"agent_id": self.pa_agent_id,
                                                        "display_name": self.pa_display_name},
            "protocol_version": self.protocol_version,
        }

    @classmethod
    def from_payload(cls, payload: object) -> AssistantConnectionStatus:
        data = _object(payload, "assistant status", required=frozenset({"mode"}))
        try:
            mode = AssistantMode(data["mode"])
        except ValueError as exc:
            raise WireError("assistant.mode must be local or symphonia") from exc
        if mode is AssistantMode.LOCAL:
            _object(data, "assistant status", allowed=frozenset({"mode"}))
            return cls(mode)
        fields = frozenset({"mode", "connection", "reason", "message", "since", "next_attempt_at", "attempts",
                            "symphonia_origin", "session_id", "pa", "protocol_version"})
        _object(data, "assistant status", allowed=fields, required=fields)
        try:
            connection = ConnectionState(data["connection"])
            reason = None if data["reason"] is None else DegradedReason(data["reason"])
        except ValueError as exc:
            raise WireError("assistant.connection or assistant.reason is unknown") from exc
        pa = data["pa"]
        if pa is not None:
            pa = _object(pa, "assistant.pa", allowed=frozenset({"agent_id", "display_name"}),
                         required=frozenset({"agent_id", "display_name"}))

        def instant(key: str) -> datetime | None:
            return None if data[key] is None else parse_instant(data[key], key)

        return cls(mode, connection, reason, data["message"], instant("since"), instant("next_attempt_at"),
                   data["attempts"], data["symphonia_origin"], data["session_id"],
                   None if pa is None else pa["agent_id"], None if pa is None else pa["display_name"],
                   data["protocol_version"])


__all__ = [
    "ANNOUNCEMENT_KIND_ATTENTION_SETTLED", "ANNOUNCEMENT_KIND_MISSION_REPORT", "ANNOUNCEMENT_KIND_QUESTION_OPENED",
    "ANNOUNCEMENT_SOURCE_KINDS",
    "ASSISTANT_MODE_ENV", "AnnouncementSource", "ActionError", "ActionRequest", "ActionResult", "ActionStatus", "ActionsPoll",
    "Announcement", "AssistantConnectionStatus", "AssistantIdentity", "AssistantMode", "AssistantModeConfig", "AssistantModeError",
    "BACKOFF_STEPS_S", "CLIENT_NAME", "CLI_MODE_LOCAL", "CLI_MODE_SYMPHONIA", "CapabilityDescriptor", "ClientIdentity",
    "ConnectionState", "DEGRADED_MESSAGES", "DegradedReason", "GREETING_CORRELATION_PREFIX", "INTERFACE",
    "LAUNCH_ID_ENV", "LAUNCH_ID_PREFIX", "LOGIN_LINK_ENV", "LOGIN_LINK_FILE_ENV",
    "LOCAL_BRAIN_REFUSED", "LOGIN_LINK_INBOX", "MaestroSession", "NOT_READY_FAILURE", "PROTOCOL_HEADER", "PROTOCOL_VERSION", "Platform",
    "RETRY_POLICY", "Refusal", "RefusalReaction", "RefusedCapability", "RegistrationResponse", "RetryPolicy", "VoiceRecap",
    "SYMPHONIA_URL_ENV", "SessionCookie", "SessionRegistration", "SideEffect", "TURN_FAILURE_SPEECH",
    "TURN_KINDS", "TURN_KIND_GREETING", "TURN_KIND_MESSAGE",
    "TurnDispatch", "TurnDispatched", "TurnFailure", "TurnOutcome", "TurnStatus", "TurnStop", "UI_CAPABILITIES", "WireError",
    "backoff_delay", "classify_refusal", "client_request_id", "failure_speech", "format_instant",
    "greeting_correlation_id", "greeting_launch_id", "login_link_inbox", "login_link_token", "new_launch_id",
    "normalize_symphonia_origin", "parse_instant", "parse_launch_id", "parse_session_cookie", "redemption_url",
    "refusal_from_payload", "resolve_assistant_mode",
    "MAX_UTTERANCE_ID_CHARS", "MAX_UTTERANCE_UTF8", "UTTERANCES_SUFFIX", "UTTERANCE_END_REASONS", "UTTERANCE_ID_PREFIX",
    "UtteranceAck", "UtteranceRequest", "utterance_id",
]
