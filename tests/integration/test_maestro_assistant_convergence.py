"""Convergence du mode assistant : la MÊME liste de tâches françaises, en Duplex GPT-Live 1.1 et en `continuous_brain`.

Slice 05 de la tâche `maestro-duplex-live11-custom-voices` (`docs/symphonia-assistant-mode.md` § 5 bis, D04 révisée).
Les deux compositions parlent au même faux PA de Symphonia (`tests/fakes/fake_symphonia.py`) à travers un Core réel
en mode assistant (`brain-turns`, `SymphoniaPersonalAssistantBrainBackend`) ; seuls les fils des fournisseurs sont
joués à la main :

- Duplex : `LiveFrontendSession` (règles de Maestro) → `LiveDelegationController` → Core → PA, et retour par
  `brain.speech.requested` → `LiveFrontendSession.speak` → `session.commentary.append` (le fil `LiveWire`). Comme dans
  `test_maestro_duplex_delegation.py`, l'ordonnanceur de parole est la seule pièce remplacée sur le retour.
- `continuous_brain` (le retour arrière) : le vrai `PersistentVoiceRuntime` + `RealtimeFrontendSession` en capture
  continue, son pont, son ordonnanceur de parole ; transcriptions `conversation.item.input_audio_transcription.
  completed` → `submit_brain_turn` → Core → PA, et retour par `response.create` sur le fil `ControlledWire`.

Ce que la liste éprouve : salut, question privée, demande d'action, correction en cours de demande, silence, panne du
PA, parole simultanée (la personne parle pendant la réponse), voix changée (Duplex : une bascule, nouvelle séance
`{"id"}` + note d'interprétation, même conversation PA ; `continuous_brain` : aucune bascule, la voix partagée reste).

Les durées relevées ici sont celles d'une horloge de test (fils en mémoire, PA local) : elles prouvent que les champs
de timing existent et s'ordonnent, JAMAIS une performance. Les pauses de la personne sont comprimées : la règle réelle
(`request_stale_gap_s` : une longue pause après une réponse du modèle est tracée `kept_after_gap`, la demande reste gardée), son seuil réduit
à 50 ms. `JARVIS_CONVERGENCE_REPORT=<fichier.json>` écrit le relevé des deux compositions (preuve de la Slice 05).
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestServer
import pytest

from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.domain.live_prompt import MAESTRO_LIVE_OPERATING_RULES
from jarvis.domain.symphonia_assistant import (
    ASSISTANT_MODE_ENV, SYMPHONIA_URL_ENV, TURN_FAILURE_SPEECH, ConnectionState, TurnFailure, resolve_assistant_mode,
)
from jarvis.domain.v2 import SpeechRequest
from jarvis.protocol.client import LocalCoreClient
from jarvis.protocol.server import LocalProtocolServer
from jarvis.runtime import realtime_audio
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.journal import RuntimeJournal
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.live_voice_runtime import LiveVoiceRuntime
from jarvis.runtime.realtime_frontend_session import RealtimeFrontendSession
from jarvis.runtime.voice_composition import resolve_voice_composition
from jarvis.runtime.voice_v2 import PersistentVoiceRuntime
from jarvis.v2_config import DEFAULT_LIVE_MODEL, VoiceArchitecture
from tests.fakes.audio_device import BufferedOutputStream
from tests.fakes.fake_symphonia import FakeSymphonia, TurnScript
from tests.integration.test_live_duplex_session import LiveWire
from tests.integration.test_voice_production_composition import ControlledWake, ControlledWire
from tests.unit.test_symphonia_brain_backend import backend_for, dispatches
from tests.unit.test_v2_voice_toggle import FakeHttpSession

TOKEN = "c" * 48
AUDIBLE = base64.b64encode(b"\0\x10" * 240).decode()
PCM = b"\1\0" * 2400
CUSTOM = "voice_68e9c2b1a7f0"
SHARED_VOICE = "marin"
PAUSE_S = 0.1  # pause comprimée de la personne entre deux tâches (> STALE_GAP_S)
STALE_GAP_S = 0.05
FAILURE_TEXT = TURN_FAILURE_SPEECH[TurnFailure.TURN_FAILED]
ENV = {ASSISTANT_MODE_ENV: "symphonia"}


@dataclass(frozen=True)
class Task:
    """Une tâche de la liste : ce que la personne dit, ce que le PA en fait, et ce que GPT-Live dit seul (Duplex)."""

    key: str
    words: tuple[str, ...]  # Duplex : un delta par élément ; continuous_brain : une transcription, leur concaténation
    business: bool  # la tâche exige le PA (données privées, action, correction d'une demande)
    answer: str | None = None  # réponse du PA
    fails: bool = False  # le PA échoue sur cette tâche
    delay_s: float = 0.0
    reflex: str | None = None  # Duplex : ce que GPT-Live répond seul (salut, interjection)

    @property
    def said(self) -> str:
        return " ".join("".join(self.words).split())


SALUT = Task("salut", ("Bonjour Maestro.",), business=False, reflex="Bonjour ! Je t'écoute.",
             answer="Bonjour ! Que puis-je faire pour vous ?")
QUESTION = Task("question_privee", ("Quel est mon prochain rendez-vous ?",), business=True,
                answer="Votre prochain rendez-vous est le point équipe, demain à 9 heures.")
ACTION = Task("action", ("Envoie un mail à Paul pour décaler la réunion de demain.",), business=True,
              answer="C'est fait : le mail à Paul est parti.", delay_s=0.3)
CORRECTION = Task("correction", ("Ajoute une réunion jeudi à 10 heures,", " non pardon, vendredi à 10 heures."),
                  business=True, answer="C'est noté : la réunion est vendredi à 10 heures.")
SILENCE = Task("silence", (), business=False)
PANNE = Task("panne_pa", ("Résume mes mails de la semaine.",), business=True, fails=True)
JOURNEE = Task("parole_simultanee", ("Raconte-moi ma journée de demain.",), business=True,
               answer="Demain : point équipe à 9 heures, déjeuner avec Claire à midi, puis la revue du projet à 15 heures.")
INTERRUPTION = Task("interruption", ("Attends.",), business=False, reflex="Oui ?",
                    answer="Je vous écoute.")
VOIX = Task("voix_changee", ("Et quel temps fera-t-il demain ?",), business=True,
            answer="Demain, il fera doux avec quelques nuages.")
TASKS = (SALUT, QUESTION, ACTION, CORRECTION, SILENCE, PANNE, JOURNEE, INTERRUPTION, VOIX)
BY_SAID = {task.said: task for task in TASKS if task.words}


def script_for(text: str) -> TurnScript:
    said = " ".join(text.split())
    # Duplex : le salut (réflexe jamais délégué) précède la première demande qui le porte.
    task = BY_SAID.get(said) or BY_SAID.get(said.removeprefix(SALUT.said).strip())
    if task is None:
        raise AssertionError(f"le PA a reçu une demande que personne n'a faite : {text!r}")
    if task.fails:
        return TurnScript(fail_code="harness_not_found", fail_message="executable not found")
    return TurnScript(answer=task.answer or "", delay_s=task.delay_s)


async def until(predicate, timeout: float = 5.0) -> None:  # noqa: ANN001
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, data in self.rows if row_kind == kind]


@dataclass
class Ledger:
    """Ce qu'une composition a fait de chaque tâche : tours PA, messages reçus par le PA, paroles émises."""

    composition: str
    pa_turns: dict[str, int] = field(default_factory=dict)
    pa_messages: dict[str, list[str]] = field(default_factory=dict)
    spoken: dict[str, list[str]] = field(default_factory=dict)
    said_before_result: dict[str, list[str]] = field(default_factory=dict)
    maestro_sessions: set[str] = field(default_factory=set)
    voice_switches: int = 0
    timings: dict[str, Any] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)

    def to_report(self) -> dict[str, Any]:
        return {"composition": self.composition, "pa_turns": self.pa_turns, "pa_messages": self.pa_messages,
                "spoken": self.spoken, "said_before_result": self.said_before_result,
                "maestro_session_count": len(self.maestro_sessions), "voice_switches": self.voice_switches,
                "timings_fake_clock": self.timings, "notes": self.notes}


@dataclass
class Stack:
    symphonia: FakeSymphonia
    core: JarvisCoreApplication
    client: LocalCoreClient
    conversation_id: str
    events: asyncio.Queue
    speech: list = field(default_factory=list)

    async def speech_for(self, correlation_id: str, timeout: float = 5.0) -> SpeechRequest:
        async with asyncio.timeout(timeout):
            while True:
                for payload in self.speech:
                    if payload.get("correlation_id") == correlation_id:
                        return SpeechRequest.from_payload(payload)
                envelope = await self.events.get()
                if envelope.message_type == "brain.speech.requested":
                    self.speech.append(dict(envelope.payload))


async def open_stack(tmp_path: Path):
    symphonia = FakeSymphonia()
    symphonia.max_wait_s = 0.2
    symphonia.answer = script_for
    await symphonia.start()
    backend, core_journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=core_journal)
    await core.start()
    mode = resolve_assistant_mode(environ={**ENV, SYMPHONIA_URL_ENV: symphonia.origin})
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=TOKEN,
                                            assistant_status=backend.assistant_status, assistant_mode=mode)._app())
    await server.start_server()
    client = LocalCoreClient(host="127.0.0.1", port=server.port, token=TOKEN)
    events = core.events.subscribe(max_queue=1024)
    await backend.start_connection()
    await until(lambda: backend.connection.state is ConnectionState.READY)
    conversation_id = (await core.sessions.current()).binding.conversation_id

    async def close() -> None:
        core.events.unsubscribe(events)
        await client.close()
        await server.close()
        await core.stop()
        await backend.close()
        await symphonia.stop()

    return Stack(symphonia, core, client, conversation_id, events), close


def settings(*, custom: bool) -> dict[str, Any]:
    """Les réglages du mode assistant ; `custom` : une voix originale de l'inventaire est choisie pour Duplex."""

    values: dict[str, Any] = {"voice_stack_settings": {"openai_realtime": {"voice": SHARED_VOICE}}}
    if custom:
        values[vp.CUSTOM_VOICES_SETTING] = [
            vp.VoiceProfile(CUSTOM, vp.DEMO_VOICE_NAME, vp.DEMO_VOICE_DESCRIPTION, 0).to_settings()]
        values[vp.LIVE_VOICE_SETTING] = CUSTOM
    return values


def composition_env(stack: Stack) -> dict[str, str]:
    return {**ENV, SYMPHONIA_URL_ENV: stack.symphonia.origin}


def account(stack: Stack, ledger: Ledger, task: Task, before: int) -> None:
    sent = dispatches(stack.symphonia)[before:]
    ledger.pa_turns[task.key] = len(sent)
    ledger.pa_messages[task.key] = [item["body"]["message"] for item in sent]
    ledger.maestro_sessions.update(item["body"]["maestro_session_id"] for item in sent)


# ====================================================================== Duplex


class DuplexDriver:
    def __init__(self, stack: Stack, journal: Journal, runtime_root: Path) -> None:
        self.stack, self.journal, self.runtime_root = stack, journal, runtime_root
        self.wire: LiveWire | None = None
        self.session: LiveFrontendSession | None = None
        self.reader: asyncio.Task | None = None
        self.wires: list[LiveWire] = []
        self.clock_ms = 0
        self.delegations = 0

    async def open(self, values: dict[str, Any]) -> None:
        composition = resolve_voice_composition(values, environ=composition_env(self.stack))
        assert composition.assistant_composition == "duplex"
        voices = LiveVoiceRuntime(vp.resolve_live_voice(values, SHARED_VOICE), runtime_root=self.runtime_root,
                                  journal=self.journal)
        wire = LiveWire()
        self.session = await voices.open(lambda voice: LiveFrontendSession.connect(
            api_key="unused", voice=voice.voice_id, context={}, connector=lambda: asyncio.sleep(0, result=wire),
            poll_interval_s=.005, architecture_config=composition.selection.config,
            assistant_mode=composition.assistant_mode, voice_description=voice.description))
        self.session.request_stale_gap_s = STALE_GAP_S
        self.wire = wire
        self.wires.append(wire)
        await self.session.attach_core(self.stack.client, self.stack.conversation_id, journal=self.journal)

        async def drain():
            async for _ in self.session.events():
                pass

        self.reader = asyncio.create_task(drain())

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
            await asyncio.gather(self.reader, return_exceptions=True)
            self.session = None

    def _interval(self) -> dict:
        self.clock_ms += 100
        return {"start_ms": self.clock_ms, "end_ms": self.clock_ms + 50}

    def user(self, text: str) -> None:
        self.wire.push({"type": "session.input_transcript.delta", "delta": text, **self._interval()})

    def model(self, text: str) -> None:
        self.wire.push({"type": "session.output_transcript.delta", "delta": text, **self._interval()})
        self.wire.push({"type": "session.output_audio.delta", "delta": AUDIBLE})

    def delegate(self) -> str:
        self.delegations += 1
        delegation_id = f"deleg-{self.delegations}"
        self.wire.push({"type": "session.delegation.created", "offset_ms": self.clock_ms,
                        "delegation": {"id": delegation_id, "type": "delegation", "target": "client"}})
        return delegation_id

    def spoken(self) -> list[str]:
        return [item["content"] for wire in self.wires for item in wire.sent
                if item["type"] == "session.commentary.append"]

    async def settle(self) -> None:
        await until(lambda: self.wire.incoming.empty())
        await asyncio.sleep(0.05)

    def correlation(self, delegation_id: str) -> str:
        return f"live:{self.stack.conversation_id}:{delegation_id}"

    async def answer(self, delegation_id: str) -> None:
        """Ce que l'ordonnanceur ferait : dire la parole que Core publie pour cette délégation, puis GPT-Live la dit."""

        request = await self.stack.speech_for(self.correlation(delegation_id))
        await self.session.speak(request)
        self.model(request.text)
        await self.settle()


async def run_duplex(tmp_path: Path) -> tuple[Ledger, Journal]:
    stack, close = await open_stack(tmp_path)
    journal, ledger = Journal(), Ledger("duplex")
    (tmp_path / "runtime").mkdir(parents=True, exist_ok=True)
    driver = DuplexDriver(stack, journal, tmp_path / "runtime")
    first = resolve_voice_composition(settings(custom=False), environ=composition_env(stack))
    try:
        await driver.open(settings(custom=False))
        start = driver.wire.sent[0]["session"]
        ledger.notes["first_session"] = {"model": start["model"], "voice": start["audio"]["output"]["voice"]}

        async def step(task: Task) -> None:
            before, spoken_before = len(dispatches(stack.symphonia)), len(driver.spoken())
            if task is SILENCE:
                # GPT-Live délègue sur un bruit : aucune parole transcrite. Rien ne part au PA, et GPT-Live n'en dit rien
                # (la personne n'a rien dit : aucun « je n'ai pas bien entendu »).
                driver.delegate()
                await until(lambda: any(data["status"] == "empty_request_nothing_said"
                                        for data in journal.of("voice.live.delegation")))
                await driver.settle()
            elif not task.business:
                for word in task.words:
                    driver.user(word)
                driver.model(task.reflex)
                await driver.settle()
            else:
                for word in task.words:
                    driver.user(word)
                delegation_id = driver.delegate()
                driver.model("Je demande à l'assistant.")
                await until(lambda: len(dispatches(stack.symphonia)) > before)
                await driver.settle()
                if task.delay_s:
                    ledger.said_before_result[task.key] = driver.spoken()[spoken_before:]
                await driver.answer(delegation_id)
            account(stack, ledger, task, before)
            ledger.spoken[task.key] = driver.spoken()[spoken_before:]
            await asyncio.sleep(PAUSE_S)

        for task in (SALUT, QUESTION, ACTION, CORRECTION, SILENCE, PANNE):
            await step(task)
        # Parole simultanée : la personne parle pendant que GPT-Live dit la réponse du PA. Le fournisseur gère la
        # coupure ; Maestro ne redit rien et ne renvoie rien au PA pour une interjection.
        before, spoken_before = len(dispatches(stack.symphonia)), len(driver.spoken())
        for word in JOURNEE.words:
            driver.user(word)
        delegation_id = driver.delegate()
        await until(lambda: len(dispatches(stack.symphonia)) > before)
        request = await stack.speech_for(driver.correlation(delegation_id))
        await driver.session.speak(request)
        driver.model(request.text[:30])  # GPT-Live commence à la dire…
        driver.user(INTERRUPTION.words[0])  # … la personne parle par-dessus
        driver.model(INTERRUPTION.reflex)
        await driver.settle()
        account(stack, ledger, JOURNEE, before)
        ledger.spoken[JOURNEE.key] = driver.spoken()[spoken_before:]
        ledger.pa_turns[INTERRUPTION.key] = len(dispatches(stack.symphonia)) - before - ledger.pa_turns[JOURNEE.key]
        ledger.pa_messages[INTERRUPTION.key] = ledger.pa_messages[JOURNEE.key][1:]
        ledger.pa_messages[JOURNEE.key] = ledger.pa_messages[JOURNEE.key][:1]
        ledger.spoken[INTERRUPTION.key] = []
        await asyncio.sleep(PAUSE_S)

        # Voix changée : la page choisit une voix originale → l'identité change (une bascule de Voice) → la séance
        # GPT-Live est rouverte avec `{"id"}` et la note d'interprétation, sur la même conversation PA.
        await driver.session.flush_observations()
        await driver.close()
        switched = resolve_voice_composition(settings(custom=True), environ=composition_env(stack))
        ledger.voice_switches = int(switched.configuration_id != first.configuration_id)
        assert resolve_voice_composition(settings(custom=True), environ=composition_env(stack)).configuration_id \
            == switched.configuration_id  # relire les mêmes réglages ne redemande aucune bascule
        await driver.open(settings(custom=True))
        start = driver.wire.sent[0]["session"]
        ledger.notes["switched_session"] = {
            "model": start["model"], "voice": start["audio"]["output"]["voice"],
            "rules_first": start["instructions"].startswith(MAESTRO_LIVE_OPERATING_RULES),
            "performance_note": vp.performance_note(vp.DEMO_VOICE_DESCRIPTION) in start["instructions"],
        }
        await step(VOIX)
        ledger.timings = duplex_timings(journal)
        ledger.notes["action_results_posted"] = len(stack.symphonia.results)
        turns = await stack.core.conversations.list_turns(stack.conversation_id, limit=100)
        ledger.notes["core_user_turns"] = [turn.content for turn in turns if turn.kind.value == "user"]
    finally:
        await driver.close()
        await close()
    return ledger, journal


def duplex_timings(journal: Journal) -> dict[str, Any]:
    delegations = journal.of("voice.live.delegation")
    submitted = [row for row in delegations if row["status"] == "brain_turn_submitted"]
    results = [row for row in delegations if row["status"] == "pa_result"]
    audio = [row for row in delegations if row["status"] == "first_audio"]
    exchanges = journal.of("voice.live.exchange")
    return {
        "submit_ms": [row["submit_ms"] for row in submitted],
        "pa_result_ms": [row["pa_result_ms"] for row in results],
        "first_audio_ms": {phase: [row["first_audio_ms"] for row in audio if row["phase"] == phase]
                           for phase in ("ack", "result")},
        "reflex_count": max((row["reflex_count"] for row in exchanges), default=0),
        "exchange_kinds": [row["kind"] for row in exchanges],
        "reflex_response_ms": [row["response_ms"] for row in exchanges if row["kind"] == "reflex"],
    }


# ====================================================================== continuous_brain


class ContinuousDriver:
    """Le vrai runtime vocal en capture continue (pile OpenAI Realtime) ; le fil du fournisseur est joué ici."""

    def __init__(self, stack: Stack, runtime_root: Path, monkeypatch) -> None:  # noqa: ANN001
        self.stack = stack
        self.wires: list[ControlledWire] = []
        self.devices: list[BufferedOutputStream] = []
        self.items = 0
        self.played: set[int] = set()
        self.hold = False
        self.held: dict | None = None
        devices = self.devices

        class Audio(realtime_audio.SoundDeviceRealtimeAudio):
            async def start(self):
                self._output = BufferedOutputStream()
                self.device = self._output
                devices.append(self._output)

        monkeypatch.setattr(realtime_audio, "SoundDeviceRealtimeAudio", Audio)

        async def factory(context):
            wire = ControlledWire()
            self.wires.append(wire)
            return await RealtimeFrontendSession.connect(
                api_key="controlled", model="gpt-realtime-2.1-mini", voice=SHARED_VOICE, context=context,
                continuous_brain=True, auto_turn=True, tools=[], session=FakeHttpSession(wire))

        self.journal = RuntimeJournal(runtime_root)
        self.runtime = PersistentVoiceRuntime(
            wakeword=ControlledWake(), core=stack.client, realtime_factory=factory, auto_turn=True,
            voice_arch=VoiceArchitecture.CONTINUOUS_BRAIN, journal=self.journal)
        self.player: asyncio.Task | None = None

    @property
    def wire(self) -> ControlledWire:
        return self.wires[-1]

    def creates(self) -> list[dict]:
        return [item["response"] for wire in self.wires for item in wire.sent if item["type"] == "response.create"]

    def spoken(self) -> list[str]:
        """Le texte que chaque `response.create` fait lire (lecture fidèle délimitée), sinon ses instructions."""

        return [verbatim(item.get("instructions", "")) for item in self.creates()]

    def user(self, text: str) -> None:
        self.items += 1
        item = f"input-{self.items}"
        self.wire.push("input_audio_buffer.speech_started", item_id=item, audio_start_ms=0)
        self.wire.push("input_audio_buffer.speech_stopped", item_id=item, audio_end_ms=100)
        self.wire.push("input_audio_buffer.committed", item_id=item, previous_item_id=None)
        self.wire.push("conversation.item.input_audio_transcription.completed", item_id=item, transcript=text)

    async def _play(self) -> None:
        """Le fournisseur : chaque `response.create` est dite jusqu'au bout, sauf celle qu'on retient (`hold`)."""

        while True:
            creates = [(index, item["response"]) for index, item in enumerate(self.wire.sent)
                       if item["type"] == "response.create" and (id(self.wire), index) not in self.played]
            for index, response in creates:
                self.played.add((id(self.wire), index))
                rid, mid = f"response-{len(self.played)}", f"message-{len(self.played)}"
                part = dict(response_id=rid, item_id=mid, content_index=0, output_index=0)
                self.wire.push("response.created", response={"id": rid, "metadata": response.get("metadata")})
                self.wire.push("response.output_item.added", response_id=rid, item={"id": mid, "type": "message"})
                self.wire.push("response.output_audio.delta", **part, delta=base64.b64encode(PCM).decode())
                if self.hold:
                    self.held = {"id": rid, "part": part, "metadata": response.get("metadata")}
                    continue
                self.finish(rid, part, response.get("metadata"))
            for device in self.devices:
                device.consume()
            await asyncio.sleep(0.005)

    def finish(self, rid: str, part: dict, metadata, status: str = "completed") -> None:  # noqa: ANN001
        self.wire.push("response.output_audio_transcript.done", **part, transcript="(lu)")
        self.wire.push("response.output_audio.done", **part)
        self.wire.push("response.done", response={
            "id": rid, "status": status, "metadata": metadata, "usage": {"input_tokens": 1, "output_tokens": 2},
            "output": [{"id": part["item_id"], "type": "message", "role": "assistant", "status": status,
                        "content": [{"type": "audio", "transcript": "(lu)"}]}]})

    async def open(self) -> None:
        await self.runtime.activate()
        await until(lambda: self.devices)
        self.player = asyncio.create_task(self._play())

    async def close(self) -> None:
        if self.player is not None:
            self.player.cancel()
            await asyncio.gather(self.player, return_exceptions=True)
        for device in self.devices:
            device.consume()
        await self.runtime.mute()

    def trace(self) -> list[dict]:
        path = self.journal.trace_path
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def verbatim(instructions: str) -> str:
    head, tail = "<<<TEXTE>>>", "<<<FIN>>>"
    if head in instructions and tail in instructions:
        return instructions.split(head, 1)[1].split(tail, 1)[0].strip()
    return instructions


def contains(spoken: list[str], text: str) -> int:
    return sum(text in item for item in spoken)


async def run_continuous(tmp_path: Path, monkeypatch) -> tuple[Ledger, ContinuousDriver]:  # noqa: ANN001
    stack, close = await open_stack(tmp_path)
    ledger = Ledger("continuous_brain")
    rollback = {**settings(custom=False), "assistant_voice_composition": "continuous_brain"}
    first = resolve_voice_composition(rollback, environ=composition_env(stack))
    assert first.assistant_composition == "continuous_brain"
    driver = ContinuousDriver(stack, tmp_path / "runtime", monkeypatch)
    try:
        await driver.open()

        async def step(task: Task) -> None:
            before, spoken_before = len(dispatches(stack.symphonia)), len(driver.spoken())
            driver.user(task.said)
            if task.business or task.answer:
                await until(lambda: len(dispatches(stack.symphonia)) > before)
                if task.delay_s:
                    await asyncio.sleep(0.1)
                    ledger.said_before_result[task.key] = driver.spoken()[spoken_before:]
                expected = FAILURE_TEXT if task.fails else task.answer
                await until(lambda: contains(driver.spoken()[spoken_before:], expected))
            await asyncio.sleep(0.15)
            account(stack, ledger, task, before)
            ledger.spoken[task.key] = driver.spoken()[spoken_before:]
            await asyncio.sleep(PAUSE_S)

        for task in (SALUT, QUESTION, ACTION, CORRECTION, SILENCE, PANNE):
            await step(task)

        # Parole simultanée : la réponse du PA est en cours de lecture quand la personne parle.
        before, spoken_before = len(dispatches(stack.symphonia)), len(driver.spoken())
        driver.hold = True
        driver.user(JOURNEE.said)
        await until(lambda: driver.held is not None)
        held = driver.held
        driver.hold, driver.held = False, None
        driver.user(INTERRUPTION.said)
        # Le pont coupe la lecture (barge-in) ; l'interjection, courte et collée à la lecture, est écartée comme
        # phrase fantôme (`short_near_playback`) : rien au PA.
        await until(lambda: {"voice.barge_in", "voice.transcript_dropped"} <= {row.get("kind") for row in driver.trace()})
        driver.finish(held["id"], held["part"], held["metadata"], status="cancelled")
        await asyncio.sleep(0.15)
        sent = dispatches(stack.symphonia)[before:]
        ledger.pa_turns[JOURNEE.key], ledger.pa_turns[INTERRUPTION.key] = 1, len(sent) - 1
        ledger.pa_messages[JOURNEE.key] = [sent[0]["body"]["message"]]
        ledger.pa_messages[INTERRUPTION.key] = [item["body"]["message"] for item in sent[1:]]
        ledger.maestro_sessions.update(item["body"]["maestro_session_id"] for item in sent)
        ledger.spoken[JOURNEE.key] = driver.spoken()[spoken_before:]  # tout ce qui a été lu depuis la demande
        ledger.spoken[INTERRUPTION.key] = []  # compté dans la fenêtre ci-dessus : rien d'autre n'a été lu
        rows = driver.trace()
        barge = [row["data"] for row in rows if row.get("kind") == "voice.barge_in"][-1]
        dropped = [row["data"] for row in rows if row.get("kind") == "voice.transcript_dropped"][-1]
        ledger.notes["barge_in"] = {"played_ms": barge.get("played_ms"), "dropped_reason": dropped.get("reason")}
        ledger.notes["barge_in_wire"] = sorted({item["type"] for item in driver.wire.sent
                                                if item["type"] in {"response.cancel", "conversation.item.truncate",
                                                                    "output_audio_buffer.clear"}})
        await asyncio.sleep(PAUSE_S)

        # Voix changée : `live_voice` n'atteint jamais Realtime ; l'identité ne bouge pas, aucune bascule.
        switched = resolve_voice_composition({**settings(custom=True), "assistant_voice_composition": "continuous_brain"},
                                             environ=composition_env(stack))
        ledger.voice_switches = int(switched.configuration_id != first.configuration_id)
        ledger.notes["switched_live_voice"] = switched.live_voice
        await step(VOIX)
        ledger.notes["action_results_posted"] = len(stack.symphonia.results)
        turns = await stack.core.conversations.list_turns(stack.conversation_id, limit=100)
        ledger.notes["core_user_turns"] = [turn.content for turn in turns if turn.kind.value == "user"]
        # Chaque réponse lue jusqu'au bout laisse sa marque de premier audio (la lecture coupée par la personne peut ne
        # jamais atteindre le haut-parleur : elle est exclue). Attendre la dernière avant de relire la trace.
        def corr(kind: str) -> set[str]:
            return {row["data"]["correlation_id"] for row in driver.trace() if row.get("kind") == kind}

        cut = {row["data"]["correlation_id"] for row in driver.trace()
               if row.get("kind") == "voice.turn_evidence" and row["data"].get("text") == JOURNEE.said}
        await until(lambda: corr("voice.brain_turn_submitted") - cut <= corr("voice.latency.first_brain_audio"))
        rows = driver.trace()
        ledger.timings = {
            "brain_turn_accepted": [row.get("data", {}).get("elapsed_ms") for row in rows
                                    if row.get("kind") == "voice.latency.brain_turn_accepted"],
            "first_brain_audio": [row.get("data", {}).get("elapsed_ms") for row in rows
                                  if row.get("kind") == "voice.latency.first_brain_audio"],
            "trace_kinds": sorted({row.get("kind") for row in rows if str(row.get("kind", "")).startswith("voice.")}),
        }
    finally:
        await driver.close()
        await close()
    return ledger, driver


# ====================================================================== la convergence

DUPLEX_PA_TURNS = {"salut": 0, "question_privee": 1, "action": 1, "correction": 1, "silence": 0, "panne_pa": 1,
                   "parole_simultanee": 1, "interruption": 0, "voix_changee": 1}
#: `continuous_brain` n'a pas de réflexe : tout ce qui est entendu et adressé va au PA, le salut compris.
CONTINUOUS_PA_TURNS = {**DUPLEX_PA_TURNS, "salut": 1}
BUSINESS = [task for task in TASKS if task.business]


def expected_speech(task: Task) -> str:
    return FAILURE_TEXT if task.fails else task.answer


async def test_the_same_french_task_list_converges_on_both_assistant_compositions(tmp_path, monkeypatch):
    duplex, journal = await run_duplex(tmp_path / "duplex")
    continuous, _driver = await run_continuous(tmp_path / "continuous", monkeypatch)
    report = {"note": "timings_fake_clock: in-memory wires and a local fake PA; structure only, never performance",
              "duplex": duplex.to_report(), "continuous_brain": continuous.to_report()}
    if os.environ.get("JARVIS_CONVERGENCE_REPORT"):
        Path(os.environ["JARVIS_CONVERGENCE_REPORT"]).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                                 encoding="utf-8")

    # Un tour PA par demande métier dans les deux ; aucun pour un réflexe en Duplex.
    assert duplex.pa_turns == DUPLEX_PA_TURNS
    assert continuous.pa_turns == CONTINUOUS_PA_TURNS
    for task in BUSINESS:
        # Le PA reçoit la même demande, entière (correction comprise), quelle que soit la composition.
        # Duplex : un réflexe jamais délégué (le salut) reste dans la demande jusqu'à la délégation suivante,
        # qui le porte en tête (mieux vaut une phrase de trop qu'une demande perdue).
        assert continuous.pa_messages[task.key] == [task.said], task.key
        assert len(duplex.pa_messages[task.key]) == 1, task.key
        sent = duplex.pa_messages[task.key][0]
        assert sent.endswith(task.said) and sent[:-len(task.said)] in ("", SALUT.said), task.key
        # Ce que le PA répond (ou l'échec) est dit une fois, jamais deux.
        for ledger in (duplex, continuous):
            assert contains(ledger.spoken[task.key], expected_speech(task)) == 1, (ledger.composition, task.key)
    assert continuous.pa_messages["salut"] == [SALUT.said] and duplex.spoken["salut"] == []

    # Aucune confirmation fantôme : rien n'est dit de l'action avant le résultat du PA ; aucune action exécutée.
    for ledger in (duplex, continuous):
        assert ledger.said_before_result == {"action": []}
        assert ledger.notes["action_results_posted"] == 0
        others = [text for key, said in ledger.spoken.items() if key != ACTION.key for text in said]
        assert not any("C'est fait" in text for text in others), ledger.composition
        # La panne du PA est dite telle quelle, et rien d'autre sur cette tâche.
        assert ledger.spoken[PANNE.key] == [FAILURE_TEXT]

    # Silence : rien au PA, et personne n'est prévenu d'une demande que la personne n'a pas faite ; le retour arrière se tait.
    assert duplex.spoken["silence"] == [] and continuous.spoken["silence"] == []

    # Parole simultanée : l'interjection n'atteint pas le PA et rien n'est redit. Duplex laisse le fournisseur gérer
    # la coupure (la réponse du PA reste donnée à GPT-Live, une fois) ; le retour arrière coupe sa lecture
    # (annulation + troncature) et écarte l'interjection comme phrase fantôme.
    assert duplex.spoken[JOURNEE.key] == continuous.spoken[JOURNEE.key] == [JOURNEE.answer]
    assert continuous.notes["barge_in"]["dropped_reason"] == "short_near_playback"
    assert continuous.notes["barge_in_wire"] == ["conversation.item.truncate", "response.cancel"]

    # Voix changée : Duplex fait UNE bascule, rouvre GPT-Live 1.1 avec `{"id"}` et la note après les règles ; le
    # retour arrière n'en fait aucune (la voix originale n'atteint jamais Realtime).
    assert duplex.notes["first_session"] == {"model": DEFAULT_LIVE_MODEL, "voice": SHARED_VOICE}
    assert duplex.notes["switched_session"] == {"model": DEFAULT_LIVE_MODEL, "voice": {"id": CUSTOM},
                                                "rules_first": True, "performance_note": True}
    assert duplex.voice_switches == 1 and continuous.voice_switches == 0
    assert continuous.notes["switched_live_voice"] is None
    # Même conversation PA de bout en bout, bascule comprise : une seule Maestro Session, un seul fil Core.
    for ledger, turns in ((duplex, DUPLEX_PA_TURNS), (continuous, CONTINUOUS_PA_TURNS)):
        assert len(ledger.maestro_sessions) == 1
        assert len(ledger.notes["core_user_turns"]) == sum(turns.values())
        assert ledger.notes["core_user_turns"][-1] == VOIX.said

    # Traces : les champs de timing que la Slice 05 lit existent et s'ordonnent (horloge de test, pas une mesure).
    delegated = sum(DUPLEX_PA_TURNS.values())
    timings = duplex.timings
    assert len(timings["submit_ms"]) == len(timings["pa_result_ms"]) == delegated
    assert all(isinstance(value, int) and value >= 0 for value in timings["submit_ms"] + timings["pa_result_ms"])
    assert all(result >= submit for submit, result in zip(timings["submit_ms"], timings["pa_result_ms"]))
    assert len(timings["first_audio_ms"]["ack"]) == len(timings["first_audio_ms"]["result"]) == delegated
    assert timings["reflex_count"] == 2 and len(timings["reflex_response_ms"]) == 2
    reflexes = [row for row in journal.of("voice.live.exchange") if row["kind"] == "reflex"]
    assert [row["user_text"] for row in reflexes] == [SALUT.said, INTERRUPTION.said]
    assert all(row["answered_without_delegation"] and not row["delegation_ids"] for row in reflexes)
    assert len(continuous.timings["brain_turn_accepted"]) == sum(CONTINUOUS_PA_TURNS.values())
    # La lecture coupée par la parole simultanée peut ne jamais atteindre le haut-parleur : pas de premier audio.
    assert sum(CONTINUOUS_PA_TURNS.values()) - 1 <= len(continuous.timings["first_brain_audio"]) \
        <= sum(CONTINUOUS_PA_TURNS.values())
