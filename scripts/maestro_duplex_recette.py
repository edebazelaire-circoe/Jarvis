#!/usr/bin/env python3
"""Recette fournisseur réel : Duplex GPT-Live 1.1 du mode assistant et voix originales (Slice 05 de la tâche
`maestro-duplex-live11-custom-voices`, `tasks/.../slices/05-final-e2e/RUNBOOK.md`).

À lancer sur le PC Windows qui porte la clé OpenAI (décision Human Q1 : aucune clé sur le VPS), depuis la racine du
dépôt, branche de la tâche à jour :

    .venv\\Scripts\\python.exe scripts\\maestro_duplex_recette.py                       # plan seul, rien de facturé
    .venv\\Scripts\\python.exe scripts\\maestro_duplex_recette.py --steps all             # a b d e f (≈ 1 min de GPT-Live)
    .venv\\Scripts\\python.exe scripts\\maestro_duplex_recette.py --create-voice --steps custom-session,preview

Étapes (chacune choisie explicitement ; chacune ouvre une séance GPT-Live courte, facturée à la minute active) :

- `session` (a) : une séance `gpt-live-1.1` réelle ; l'écho `session.started.session.model` (alias ou instantané daté),
  la fermeture `session.closed` et ses secondes facturées.
- `delegation` (b) : une question française synthétisée (TTS OpenAI) entre dans une séance aux règles de Maestro ; la
  délégation client part vers un Core de bac à sable dont le PA est un faux qui répond un texte de plus de 450 octets ;
  la réponse revient en `session.commentary.append` sur le `delegation_id`, découpée en segments, chacun accusé.
- `custom-session` (d) : une séance avec `audio.output.voice = {"id": "voice_…"}` et la note d'interprétation.
- `preview` (e) : l'écoute de la page (`render_preview`) : une phrase en `commentary` hors délégation
  (`delegation_id: null`), SANS audio d'entrée ; le WAV est écrit dans le dossier de preuves.
- `unknown-voice` (f) : un identifiant `voice_…` inconnu ; la forme du refus (événement `error` ou fermeture) et la
  reprise sur la voix intégrée (`LiveVoiceRuntime`, `voice.live_voice.refused`).
- `--create-voice` (c) : à part, parce qu'il consomme une des 100 voix de l'organisation (et que la création est
  refusée aux organisations en Zero Data Retention) : crée UNE voix avec la description de démonstration, la range
  dans l'inventaire du bac à sable et ne la recrée jamais si elle y est déjà. `--voice-id voice_…` réutilise une voix
  existante (créée depuis les Réglages, par exemple) sans rien créer.

Sorties : `<out>/recette.json` et `<out>/recette.md` (modèle, transport, voix, durées, secondes facturées, événements
vus, échecs), `<out>/preview-*.wav`. La clé n'est jamais écrite ni affichée : chaque texte sorti est passé par
`redact`, et l'écriture refuse un rapport qui la contiendrait encore. Les audios sont résumés en octets.

Sécurité : ne démarre, n'arrête ni ne touche JAMAIS le JARVIS vivant du poste. La clé est LUE (lecture seule) dans
`OPENAI_API_KEY` ou dans les réglages du Control Center (`--settings`, par défaut ceux de ce dépôt) ; le Core de
l'étape `delegation` vit dans `<out>/sandbox` (sa propre racine de données) sur un port éphémère de bouclage, les ports
du JARVIS vivant (17653, 17654) sont refusés.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FORBIDDEN_PORTS = {17653, 17654}
STEPS = ("session", "delegation", "custom-session", "preview", "unknown-voice")
#: `--steps all` : tout ce qui ne crée rien chez le fournisseur.
ALL_STEPS = STEPS
UNKNOWN_VOICE_ID = "voice_recette_inconnue_0000"
#: Silence après la dernière parole au bout duquel la réponse est jugée dite ; plafond de la parole d'une réponse.
QUIET_S = 2.5
SPEAK_CAP_S = 40.0
FALLBACK_VOICE = "marin"
#: La question de l'étape `delegation` : privée, donc à déléguer selon les règles de Maestro.
UTTERANCE = "Maestro, quel est mon prochain rendez-vous dans mon agenda ?"
#: La réponse du faux PA : plus de 450 octets UTF-8, donc au moins deux segments `commentary`.
PA_ANSWER = (
    "Votre prochain rendez-vous est le point équipe de demain matin, à neuf heures, dans la grande salle du deuxième "
    "étage. Claire a ajouté deux sujets à l'ordre du jour : le planning des livraisons de janvier et le recrutement "
    "d'un second développeur pour l'équipe mobile. Ensuite, à onze heures trente, vous avez un appel de vingt minutes "
    "avec le fournisseur d'hébergement pour renégocier le contrat. L'après-midi est libre jusqu'à seize heures, où "
    "commence la revue mensuelle du projet Atlas, prévue pour durer une heure et demie."
)
SECRET_PATTERNS = (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.]{8,}"))
SECRET_KEYS = re.compile(r"(?i)(api[_-]?key|authorization|secret|token|password)")
AUDIO_EVENT_TYPES = {"session.output_audio.delta", "session.input_audio.append"}


# ====================================================================== pur : clés, plan, événements, rapport


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Copie de `value` sans secret : clés nommées comme des secrets masquées, valeurs `secrets` et motifs `sk-…`."""

    if isinstance(value, dict):
        return {key: ("[redacted]" if SECRET_KEYS.search(str(key)) else redact(item, secrets))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        text = value
        for secret in secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        for pattern in SECRET_PATTERNS:
            text = pattern.sub("[redacted]", text)
        return text
    return value


def summarize_wire(direction: str, message: dict[str, Any]) -> dict[str, Any]:
    """Un message du fil GPT-Live, réduit à ce qu'une preuve garde : jamais d'audio, ni d'instructions en clair."""

    kind = str(message.get("type") or "")
    row: dict[str, Any] = {"dir": direction, "type": kind}
    if kind in AUDIO_EVENT_TYPES:
        encoded = message.get("delta") if direction == "in" else message.get("audio")
        row["audio_b64_chars"] = len(encoded) if isinstance(encoded, str) else 0
        if direction == "in":
            row["voiced"] = voiced(encoded)
        return row
    if kind == "session.start":
        session = message.get("session") or {}
        instructions = str(session.get("instructions") or "")
        row.update({"model": session.get("model"), "voice": ((session.get("audio") or {}).get("output") or {}).get("voice"),
                    "delegation": session.get("delegation"), "store": session.get("store"),
                    "instructions_utf8": len(instructions.encode("utf-8")),
                    "instructions_sha256": hashlib.sha256(instructions.encode("utf-8")).hexdigest()[:16],
                    "performance_note": "Interprétation vocale" in instructions})
        return row
    if kind.endswith(".append"):
        content = str(message.get("content") or "")
        row.update({"event_id": message.get("event_id"), "delegation_id": message.get("delegation_id"),
                    "content_utf8": len(content.encode("utf-8")), "content": content[:200]})
        return row
    for key in ("event_id", "client_event_id", "reason", "offset_ms", "start_ms", "end_ms", "delta", "usage",
                "delegation", "error", "context_window"):
        if key in message:
            row[key] = message[key]
    if isinstance(message.get("session"), dict):
        session = message["session"]
        row["session"] = {key: session.get(key) for key in ("id", "model", "status", "expires_at") if key in session}
    return row


def voiced(encoded: object) -> bool:
    """Vrai quand un bloc audio du fournisseur n'est pas du silence (GPT-Live en diffuse en continu)."""

    import base64
    import binascii
    from jarvis.runtime.live_frontend_session import is_silent_pcm16
    if not isinstance(encoded, str) or not encoded:
        return False
    try:
        return not is_silent_pcm16(base64.b64decode(encoded, validate=True))
    except (binascii.Error, ValueError):
        return False


def facts_of(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Ce que les événements d'une séance prouvent : écho du modèle, voix envoyée, délégations, appends, fin, erreurs."""

    sent = [row for row in events if row["dir"] == "out"]
    seen = [row for row in events if row["dir"] == "in"]
    start = next((row for row in sent if row["type"] == "session.start"), None)
    started = next((row for row in seen if row["type"] == "session.started"), None)
    closed = next((row for row in seen if row["type"] == "session.closed"), None)
    appends = [row for row in sent if row["type"].endswith(".append") and row["type"] != "session.input_audio.append"]
    acked = {row.get("client_event_id") for row in seen if row["type"].endswith(".appended")}
    usage = (closed or {}).get("usage") or {}
    return {
        "requested_model": (start or {}).get("model"),
        "voice_sent": (start or {}).get("voice"),
        "performance_note_sent": (start or {}).get("performance_note"),
        "started": started is not None,
        "echoed_model": ((started or {}).get("session") or {}).get("model"),
        "provider_session_id": ((started or {}).get("session") or {}).get("id"),
        "closed_reason": (closed or {}).get("reason"),
        "billed_seconds": usage.get("seconds") if isinstance(usage, dict) else None,
        "delegations": [((row.get("delegation") or {}).get("id")) for row in seen
                        if row["type"] == "session.delegation.created"],
        "appends": [{"channel": row["type"].removeprefix("session.").removesuffix(".append"),
                     "delegation_id": row.get("delegation_id"), "utf8": row.get("content_utf8"),
                     "acked": row.get("event_id") in acked} for row in appends],
        "errors": [row.get("error") for row in seen if row["type"] == "error"],
        "output_audio_b64_chars": sum(row.get("audio_b64_chars", 0) for row in seen
                                      if row["type"] == "session.output_audio.delta"),
        "output_voiced_b64_chars": sum(row.get("audio_b64_chars", 0) for row in seen
                                       if row["type"] == "session.output_audio.delta" and row.get("voiced")),
        "event_types": sorted({row["type"] for row in events}),
    }


def plan(steps: list[str], *, key_present: bool, create_voice: bool, voice_id: str | None,
         inventory_voice: str | None) -> list[dict[str, Any]]:
    """Ce que la recette fera, étape par étape, et pourquoi elle en saute une ; aucune décision implicite."""

    rows: list[dict[str, Any]] = []
    custom = voice_id or inventory_voice
    if create_voice:
        rows.append({"step": "create-voice", "run": key_present,
                     "reason": None if key_present else "no_key",
                     "reuses": inventory_voice if inventory_voice and not voice_id else None})
    for step in steps:
        reason = None
        if not key_present:
            reason = "no_key"
        elif step == "custom-session" and not (custom or create_voice):
            reason = "no_custom_voice: pass --voice-id voice_… or --create-voice"
        rows.append({"step": step, "run": reason is None, "reason": reason})
    return rows


def parse_steps(raw: str | None) -> list[str]:
    if not raw:
        return []
    names = [name.strip() for name in raw.split(",") if name.strip()]
    if names == ["all"]:
        return list(ALL_STEPS)
    unknown = [name for name in names if name not in STEPS]
    if unknown:
        raise SystemExit(f"étapes inconnues : {', '.join(unknown)} (connues : {', '.join(STEPS)}, all)")
    return list(dict.fromkeys(names))


def markdown(report: dict[str, Any]) -> str:
    lines = [f"# Recette GPT-Live — {report['started_at']}", "",
             f"- Modèle demandé : `{report['model']}` — transport : {report['transport']}",
             f"- Clé : {report['key_source']} (jamais écrite) — bac à sable : `{report['sandbox']}`", ""]
    for step in report["steps"]:
        lines.append(f"## {step['step']} — {step['status']}")
        if step.get("reason"):
            lines.append(f"- Raison : {step['reason']}")
        for key, value in (step.get("facts") or {}).items():
            if key == "event_types":
                continue
            lines.append(f"- {key} : `{json.dumps(value, ensure_ascii=False)}`")
        if step.get("wall_s") is not None:
            lines.append(f"- Durée murale : {step['wall_s']:.1f} s")
        for failure in step.get("failures") or []:
            lines.append(f"- ÉCHEC : {failure}")
        lines.append("")
    return "\n".join(lines)


def write_report(out: Path, report: dict[str, Any], secrets: tuple[str, ...]) -> tuple[Path, Path]:
    clean = redact(report, secrets)
    text = json.dumps(clean, ensure_ascii=False, indent=2)
    md = markdown(clean)
    for secret in secrets:
        if secret and (secret in text or secret in md):  # pragma: no cover - redact() already removed it
            raise SystemExit("refus : le rapport contiendrait la clé")
    out.mkdir(parents=True, exist_ok=True)
    (out / "recette.json").write_text(text, encoding="utf-8")
    (out / "recette.md").write_text(md, encoding="utf-8")
    return out / "recette.json", out / "recette.md"


# ====================================================================== clé et inventaire (lecture seule)


def read_key(settings_path: Path | None) -> tuple[str, str]:
    """La clé OpenAI et sa source (`env`, `settings`, `absent`) ; les réglages sont lus, jamais écrits."""

    value = os.environ.get("OPENAI_API_KEY", "").strip()
    if value:
        return value, "env OPENAI_API_KEY"
    from jarvis.runtime import credentials
    path = settings_path or default_settings_path()
    if path.is_file():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "", f"absent (réglages illisibles : {path.name})"
        value = credentials.secret_for(settings if isinstance(settings, dict) else {}, "openai")
        if value:
            return value, f"réglages du Control Center ({path.name}, lecture seule)"
    return "", "absent"


def default_settings_path() -> Path:
    from jarvis.data_root import resolve_runtime_root
    return resolve_runtime_root(project_root=ROOT, dev_default=ROOT / "runtime") / "control-center-settings.json"


def inventory_path(out: Path) -> Path:
    return out / "sandbox" / "runtime" / "control-center-settings.json"


def read_inventory(out: Path) -> dict[str, Any]:
    path = inventory_path(out)
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}


def demo_voice_in(settings: dict[str, Any]) -> str | None:
    from jarvis.runtime import voice_profiles as vp
    wanted = vp.parse_creation_request({"name": vp.DEMO_VOICE_NAME, "description": vp.DEMO_VOICE_DESCRIPTION})
    found = vp.find_duplicate(settings, wanted)
    return found.id if found else None


# ====================================================================== réseau


class Recorder:
    """Toutes les séances d'une étape : chaque connexion a sa liste d'événements résumés (`summarize_wire`)."""

    def __init__(self) -> None:
        self.sessions: list[list[dict[str, Any]]] = []
        #: Dernier bloc audio NON silencieux reçu (horloge monotone), pour finir quand la voix s'est tue.
        self.last_voiced: float | None = None

    def connector(self, inner):  # noqa: ANN001, ANN201 - LiveConnector
        recorder = self

        class Transport:
            def __init__(self, transport) -> None:  # noqa: ANN001
                self.inner, self.events = transport, []
                recorder.sessions.append(self.events)
                self.opened = time.monotonic()

            def _note(self, direction: str, message: dict[str, Any]) -> None:
                row = summarize_wire(direction, message)
                row["t_ms"] = int((time.monotonic() - self.opened) * 1000)
                if row.get("voiced"):
                    recorder.last_voiced = time.monotonic()
                self.events.append(row)

            async def send_json(self, value):  # noqa: ANN001
                self._note("out", value)
                await self.inner.send_json(value)

            async def receive_json(self):
                value = await self.inner.receive_json()
                if isinstance(value, dict):
                    self._note("in", value)
                return value

            async def close(self) -> None:
                await self.inner.close()

        async def connect():
            return Transport(await inner())

        return connect


@dataclass
class StepResult:
    step: str
    status: str = "skipped"
    reason: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    wall_s: float | None = None
    sessions: list[list[dict[str, Any]]] = field(default_factory=list)
    journal: list[dict[str, Any]] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return {"step": self.step, "status": self.status, "reason": self.reason, "facts": self.facts,
                "failures": self.failures, "wall_s": self.wall_s, "sessions": self.sessions, "journal": self.journal}


class Journal:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        if kind.startswith(("voice.live.", "voice.prompt")) or kind.startswith("voice.live_voice."):
            self.rows.append({"kind": kind, "level": level, "data": data or {}})


def assistant_config(model: str):  # noqa: ANN201 - DuplexVoiceConfig
    """La configuration Duplex du mode assistant, par le résolveur de production (aucune connexion à Symphonia)."""

    from dataclasses import replace
    from jarvis.domain.voice_architecture import VoiceModelRef
    from jarvis.runtime.voice_composition import resolve_voice_composition
    composition = resolve_voice_composition({}, environ={"JARVIS_ASSISTANT_MODE": "symphonia",
                                                         "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:9"})
    return replace(composition.selection.config, conversation_model=VoiceModelRef("openai", model))


def recette_identity(voice: str, description: str | None):  # noqa: ANN201 - MaestroIdentity
    """Une identité de recette, pas celle de Maestro (détenue par Symphonia) : la recette mesure le fournisseur."""

    from jarvis.domain.maestro_identity import MaestroIdentity
    from jarvis.runtime.voice_profiles import with_performance_note
    instructions, note = with_performance_note(
        "Session de recette technique. Réponds en français, en une phrase courte.", description)
    return MaestroIdentity(held=False, revision=0, rules_id="recette", instructions=instructions, addition="",
                           live_voice="", previous_voice="", custom_voices=(), session_voice=voice,
                           note_added=bool(note["added"]))


async def open_live(key: str, recorder: Recorder, model: str, *, voice: str, description: str | None = None):
    from jarvis.adapters.openai_live_frontend import aiohttp_live_connector
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    return await LiveFrontendSession.connect(
        api_key=key, voice=voice, context={}, connector=recorder.connector(aiohttp_live_connector(key)),
        architecture_config=assistant_config(model), assistant_mode=True,
        identity=recette_identity(voice, description))


async def drain(session) -> None:  # noqa: ANN001
    async for _ in session.events():
        pass


async def close_live(session, reader: asyncio.Task | None) -> None:  # noqa: ANN001
    try:
        await asyncio.wait_for(session.close(), 15)
    finally:
        if reader is not None:
            try:
                await asyncio.wait_for(reader, 15)
            except (TimeoutError, asyncio.CancelledError):
                reader.cancel()


async def step_session(key: str, model: str, result: StepResult) -> None:
    recorder = Recorder()
    session = await open_live(key, recorder, model, voice=FALLBACK_VOICE)
    reader = asyncio.create_task(drain(session))
    await asyncio.sleep(2.0)
    await close_live(session, reader)
    result.sessions = recorder.sessions
    result.facts = facts_of(recorder.sessions[0])
    from jarvis.adapters.openai_live_frontend import _echo_matches
    result.facts["echo_accepted_by_adapter"] = _echo_matches(model, result.facts["echoed_model"])
    if not result.facts["started"]:
        result.failures.append("no session.started")
    if result.facts["billed_seconds"] is None:
        result.failures.append("no usage seconds in session.closed")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    if port in FORBIDDEN_PORTS:  # pragma: no cover - ephemeral ports never land there, but never trust
        raise SystemExit("refus : port du JARVIS vivant")
    return port


class StubPA:
    """Le PA de la recette : répond `PA_ANSWER` à tout tour (le vrai PA n'est pas l'objet de cette preuve)."""

    def __init__(self) -> None:
        self.turns: list[str] = []
        #: Slice 12 : les tours de parole que la voix remet à Core (`POST …/utterances`), tels quels.
        self.utterances: list[str] = []

    def submit_utterance(self, request):  # noqa: ANN001, ANN201
        self.utterances.append(request.text)
        return {"utterance_id": request.utterance_id, "status": "queued", "pending": 0}

    async def run_turn(self, turn, state, emit):  # noqa: ANN001 - Core préfère le contexte
        return await self.run_turn_with_context(turn, None, emit)

    async def run_turn_with_context(self, turn, context, emit):  # noqa: ANN001
        from jarvis.domain.v2 import BrainEvent, BrainEventKind, BrainTurnResult, SpeechKind, SpeechRequest
        self.turns.append(turn.text)
        await emit.emit(BrainEvent(kind=BrainEventKind.SPEECH, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id,
                                   speech=SpeechRequest(conversation_id=turn.conversation_id, text=PA_ANSWER,
                                                        kind=SpeechKind.RESULT, correlation_id=turn.correlation_id)))
        return BrainTurnResult(correlation_id=turn.correlation_id, public_summary=PA_ANSWER)


async def synthesize(key: str, text: str) -> bytes:
    """La question, dite par le TTS d'OpenAI : PCM 16 bits mono 24 kHz, le format d'entrée de GPT-Live."""

    import httpx
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post("https://api.openai.com/v1/audio/speech", headers={"Authorization": f"Bearer {key}"},
                                      json={"model": "gpt-4o-mini-tts", "voice": "alloy", "input": text,
                                            "response_format": "pcm"})
        response.raise_for_status()
        return response.content


async def step_delegation(key: str, model: str, out: Path, result: StepResult, *, wait_s: float) -> None:
    from aiohttp.test_utils import TestServer
    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain.v2 import SpeechKind, SpeechRequest
    from jarvis.protocol.client import LocalCoreClient
    from jarvis.protocol.server import LocalProtocolServer

    sandbox = out / "sandbox"
    pcm = await synthesize(key, UTTERANCE)
    pa, journal, recorder = StubPA(), Journal(), Recorder()
    # Toute lecture de la racine de données par ce processus tombe dans le bac à sable, jamais la racine vivante.
    previous_root = os.environ.get("JARVIS_DATA_ROOT")
    os.environ["JARVIS_DATA_ROOT"] = str(sandbox / "data")
    core = JarvisCoreApplication(data_root=sandbox / "data", brain_backend=pa)
    await core.start()
    token = os.urandom(24).hex()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token)._app(), port=free_port())
    await server.start_server()
    client = LocalCoreClient(host="127.0.0.1", port=server.port, token=token)
    events = core.events.subscribe(max_queue=256)
    session = reader = None
    try:
        conversation_id = (await core.sessions.current()).binding.conversation_id
        session = await open_live(key, recorder, model, voice=FALLBACK_VOICE)
        await session.attach_core(client, conversation_id, journal=journal)
        reader = asyncio.create_task(drain(session))
        began = time.monotonic()
        for offset in range(0, len(pcm), 4800):  # 100 ms, au rythme réel
            await session.send_audio(pcm[offset:offset + 4800])
            await asyncio.sleep(0.1)
        silence = b"\0" * 4800
        spoken_at: float | None = None
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            await session.send_audio(silence)
            if spoken_at is not None and recorder.last_voiced is not None and recorder.last_voiced > spoken_at \
                    and time.monotonic() - recorder.last_voiced > QUIET_S:
                break  # GPT-Live a dit la réponse et s'est tu : la séance (facturée) s'arrête là
            await asyncio.sleep(0.1)
            if pa.utterances and spoken_at is None:
                result.facts["utterance_after_s"] = round(time.monotonic() - began, 2)
                spoken_at = time.monotonic()
                # Ce que Speech ferait : publier la réponse, que la voix dit en contexte de séance (jamais sur une délégation).
                await session.speak(SpeechRequest(conversation_id=conversation_id, text=PA_ANSWER, kind=SpeechKind.RESULT,
                                                  correlation_id="recette:speech"))
                deadline = time.monotonic() + SPEAK_CAP_S
    finally:
        core.events.unsubscribe(events)
        if session is not None:
            await close_live(session, reader)
        await client.close()
        await server.close()
        await core.stop()
        if previous_root is None:
            os.environ.pop("JARVIS_DATA_ROOT", None)
        else:
            os.environ["JARVIS_DATA_ROOT"] = previous_root
    result.sessions = recorder.sessions
    result.journal = journal.rows
    facts = facts_of(recorder.sessions[0]) if recorder.sessions else {}
    facts["pa_turns"] = pa.turns
    facts["utterances"] = pa.utterances
    commentary = [row for row in facts.get("appends", []) if row["channel"] == "commentary"]
    facts["commentary_segments"] = len(commentary)
    facts["commentary_on_session"] = all(row["delegation_id"] is None for row in commentary)
    facts["commentary_max_utf8"] = max((row["utf8"] or 0 for row in commentary), default=0)
    timings = [row["data"] for row in journal.rows if row["kind"] == "voice.live.delegation"]
    facts["delegation_timings"] = [{key: row.get(key) for key in ("status", "submit_ms", "pa_result_ms",
                                                                   "first_audio_ms", "phase")} for row in timings]
    result.facts = facts
    if recorder.sessions and any(row.get("type") == "session.start" and row.get("delegation")
                                 for row in recorder.sessions[0]):
        result.failures.append("session.start declared a delegation: the voice must only converse")
    if len(pa.utterances) != 1:
        result.failures.append(f"expected the question handed over once as an utterance, got {len(pa.utterances)}")
    if pa.turns:
        result.failures.append(f"the voice handed a PA turn to Core ({len(pa.turns)}): it must only send utterances")
    if commentary and not facts["commentary_on_session"]:
        result.failures.append("a commentary append carried a delegation id")
    if commentary and (len(commentary) < 2 or not all(row["acked"] for row in commentary)):
        result.failures.append("the answer was not sent as several acknowledged segments")


async def step_custom_session(key: str, model: str, voice_id: str, description: str | None,
                              result: StepResult) -> None:
    recorder = Recorder()
    session = await open_live(key, recorder, model, voice=voice_id, description=description)
    reader = asyncio.create_task(drain(session))
    await asyncio.sleep(2.0)
    await close_live(session, reader)
    result.sessions = recorder.sessions
    result.facts = facts_of(recorder.sessions[0])
    if result.facts["voice_sent"] != {"id": voice_id}:
        result.failures.append("the session did not send audio.output.voice as {\"id\"}")
    if not result.facts["started"]:
        result.failures.append("GPT-Live did not start a session with this voice")


async def step_preview(key: str, model: str, voice_id: str, description: str | None, out: Path,
                       result: StepResult) -> None:
    from jarvis.adapters.openai_live_frontend import aiohttp_live_connector
    from jarvis.runtime.voice_preview import render_preview
    from jarvis.runtime.voice_profiles import LiveVoice
    recorder = Recorder()
    kind = "custom" if voice_id.startswith("voice_") else "builtin"
    preview = await render_preview(recorder.connector(aiohttp_live_connector(key)),
                                   LiveVoice(voice_id, kind, "live_voice", description=description), model=model)
    wav = out / f"preview-{voice_id}.wav"
    wav.write_bytes(preview.wav())
    result.sessions = recorder.sessions
    result.facts = facts_of(recorder.sessions[0])
    result.facts.update({"wav": wav.name, "audio_s": round(preview.audio_s, 2), "stop_reason": preview.stop_reason,
                         "closed": preview.closed, "input_audio_sent": any(
                             row["type"] == "session.input_audio.append" for row in recorder.sessions[0])})
    if preview.audio_s <= 0:
        result.failures.append("the preview produced no audio")


async def step_unknown_voice(key: str, model: str, out: Path, result: StepResult) -> None:
    from jarvis.runtime.live_voice_runtime import LiveVoiceRuntime
    from jarvis.runtime.voice_profiles import LiveVoice, LiveVoiceChoice
    recorder, journal = Recorder(), Journal()
    choice = LiveVoiceChoice(LiveVoice(UNKNOWN_VOICE_ID, "custom", "live_voice", name="inconnue"),
                             LiveVoice(FALLBACK_VOICE, "builtin", "shared"))
    runtime_root = out / "sandbox" / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    voices = LiveVoiceRuntime(choice, runtime_root=runtime_root, journal=journal)
    session = None
    try:
        session = await voices.open(lambda voice: open_live(key, recorder, model, voice=voice.voice_id))
    except RuntimeError as exc:
        result.failures.append(f"neither the unknown voice nor the fallback opened ({exc})")
    if session is not None:
        reader = asyncio.create_task(drain(session))
        await asyncio.sleep(1.0)
        await close_live(session, reader)
    result.sessions = recorder.sessions
    result.journal = journal.rows
    attempts = [facts_of(events) for events in recorder.sessions]
    result.facts = {"attempts": [{key: item[key] for key in ("voice_sent", "started", "errors", "closed_reason",
                                                             "event_types")} for item in attempts],
                    "refused_event": next((row["data"] for row in journal.rows
                                           if row["kind"] == "voice.live_voice.refused"), None),
                    "fallback_started": len(attempts) >= 2 and attempts[-1]["started"]}
    if attempts and attempts[0]["started"]:
        result.failures.append("GPT-Live STARTED a session with an unknown voice id (no refusal to observe)")
    elif not result.facts["fallback_started"]:
        result.failures.append("the fallback voice did not take over")


async def create_voice(key: str, out: Path, result: StepResult) -> str | None:
    from jarvis.adapters.openai_voices import OpenAIVoiceCreator
    from jarvis.runtime import voice_profiles as vp
    settings = read_inventory(out)
    existing = demo_voice_in(settings)
    if existing:
        result.status, result.reason = "reused", "already in the sandbox inventory: not created again"
        result.facts = {"voice_id": existing}
        return existing
    created = await OpenAIVoiceCreator(api_key=key).create(vp.DEMO_VOICE_NAME, vp.DEMO_VOICE_DESCRIPTION)
    vp.add_profile(settings, vp.VoiceProfile(created.id, created.name, vp.DEMO_VOICE_DESCRIPTION,
                                             created.created_at or int(time.time()), model=created.model))
    path = inventory_path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    result.facts = {"voice_id": created.id, "name": created.name, "model": created.model,
                    "inventory": str(path.relative_to(out))}
    print(f"Voix créée : {created.id} (rangée dans {path})")
    return created.id


# ====================================================================== orchestration


async def run(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    steps = parse_steps(args.steps)
    key, source = read_key(Path(args.settings) if args.settings else None)
    inventory_voice = demo_voice_in(read_inventory(out)) if out.exists() else None
    rows = plan(steps, key_present=bool(key), create_voice=args.create_voice, voice_id=args.voice_id,
                inventory_voice=inventory_voice)
    print(f"Clé : {source}. Modèle : {args.model}. Preuves : {out}")
    for row in rows:
        print(f"  {row['step']:<15} {'à faire' if row['run'] else 'sautée : ' + str(row['reason'])}")
    if not rows:
        print("Aucune étape demandée (--steps, --create-voice) : rien n'est lancé ni facturé.")
        return 0
    report: dict[str, Any] = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model": args.model,
                              "transport": "WebSocket wss://api.openai.com/v1/live/sessions", "key_source": source,
                              "sandbox": str(out / "sandbox"), "steps": []}
    voice_id = args.voice_id or inventory_voice
    description = None
    failed = False
    for row in rows:
        result = StepResult(row["step"])
        if not row["run"]:
            result.reason = row["reason"]
            report["steps"].append(result.to_payload())
            continue
        began = time.monotonic()
        result.status = "done"
        try:
            if row["step"] == "create-voice":
                voice_id = await create_voice(key, out, result) or voice_id
            elif row["step"] == "session":
                await step_session(key, args.model, result)
            elif row["step"] == "delegation":
                await step_delegation(key, args.model, out, result, wait_s=args.wait)
            else:
                from jarvis.runtime import voice_profiles as vp
                profile = vp.find_profile(read_inventory(out), voice_id) if voice_id else None
                description = profile.description if profile else (vp.DEMO_VOICE_DESCRIPTION if voice_id else None)
                if row["step"] == "custom-session":
                    await step_custom_session(key, args.model, voice_id, description, result)
                elif row["step"] == "preview":
                    await step_preview(key, args.model, voice_id or FALLBACK_VOICE, description, out, result)
                elif row["step"] == "unknown-voice":
                    await step_unknown_voice(key, args.model, out, result)
        except Exception as exc:  # noqa: BLE001 - argued: one failed step is reported and the next steps still run
            result.status = "error"
            result.failures.append(f"{type(exc).__name__}: {str(exc)[:300]}")
        result.wall_s = time.monotonic() - began
        if result.failures and result.status == "done":
            result.status = "failed"
        failed = failed or result.status in {"failed", "error"}
        report["steps"].append(result.to_payload())
        print(f"  {result.step:<15} {result.status} {'; '.join(result.failures)}")
    json_path, md_path = write_report(out, report, (key,))
    print(f"Rapport : {json_path} et {md_path} (sans clé). À renvoyer à agent 0.")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    from jarvis.v2_config import DEFAULT_LIVE_MODEL
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--steps", help=f"liste séparée par des virgules parmi {', '.join(STEPS)}, ou all")
    parser.add_argument("--create-voice", action="store_true",
                        help="créer UNE voix de démonstration (consomme 1 des 100 voix ; refusé en ZDR)")
    parser.add_argument("--voice-id", help="voix originale existante (voice_…) pour custom-session et preview")
    parser.add_argument("--model", default=DEFAULT_LIVE_MODEL)
    parser.add_argument("--settings", help="réglages du Control Center où lire la clé (lecture seule)")
    parser.add_argument("--wait", type=float, default=30.0, help="attente maximale de la délégation (s)")
    parser.add_argument("--out", default=str(ROOT / "tasks" / "maestro-duplex-live11-custom-voices" / "slices"
                                             / "05-final-e2e" / "evidence" / "recette"))
    args = parser.parse_args(argv)
    if args.voice_id and not args.voice_id.startswith("voice_"):
        parser.error("--voice-id attend un identifiant voice_…")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
