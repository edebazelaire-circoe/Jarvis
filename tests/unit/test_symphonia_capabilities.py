"""Capacités locales du mode assistant Symphonia (`jarvis/adapters/symphonia_capabilities.py`, Slice 04).

Ce que ces tests tiennent (`docs/symphonia-assistant-mode.md` § 10) :

- le manifeste est la liste blanche explicite, rien d'autre : `memory_search` seule en V1, `side_effect: read`, son
  action est `READ_ONLY` pour `V2ActionBroker`, son schéma est fermé et son exemple de sortie a la forme que le routeur
  rend vraiment ; sans mémoire dans Core, rien n'est annoncé ;
- un nom hors liste n'atteint jamais le routeur ; des arguments hors contrat non plus ;
- la politique de Jarvis décide : `confirm` n'est jamais accordé à distance (la confirmation en attente est retirée),
  `clarify` / `deny` sont `denied`, la mémoire absente est `unavailable` ;
- chaque échec a son code stable (budget du cerveau, portée, requête vide, défaut) ; un défaut est journalisé ;
- le vrai `CoreToolRouter` exécute `memory_search` par les outils mémoire du cerveau.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

from jarvis.adapters.symphonia_capabilities import (
    ALLOWLIST,
    CODE_CLARIFY,
    CODE_CONFIRMATION_REQUIRED,
    CODE_DENIED,
    CODE_FAILED,
    CODE_INVALID_ARGUMENTS,
    CODE_UNKNOWN,
    LocalCapabilityExecutor,
)
from jarvis.core.memory_tools import BUDGET_CODE, MemoryToolBudgetError
from jarvis.domain.memory import MemoryErrorCode, MemoryStoreError
from jarvis.domain.symphonia_assistant import (
    ActionRequest,
    ActionStatus,
    CapabilityDescriptor,
    SessionRegistration,
    SideEffect,
)
from jarvis.security.v2_policy import POLICIES, ActionImpact

NOW = datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def __call__(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        del message
        self.rows.append((kind, level, dict(data or {})))


class FakeRouter:
    """Double de `CoreToolRouter` : rend `answer` (ou lève `raises`), note chaque appel."""

    def __init__(self, answer: dict | None = None, *, memory: bool = True) -> None:
        self.answer = answer if answer is not None else {
            "disposition": "execute", "executed": True,
            "items": [{"id": "mem_1", "title": "Dentiste", "text": "Jeudi 10 h.", "level": "L1",
                       "retention": "long_term_memory", "source": "long_term_memory/mem_1", "revision": 1,
                       "why": "lexical #1"}],
            "degraded": [], "calls_left": 2}
        self.raises: BaseException | None = None
        self.memory_available = memory
        self.calls: list[tuple[str, dict, str | None]] = []
        self.confirmations: list[tuple[str, str]] = []
        self.turns_opened = 0

    def open_memory_turn(self) -> None:
        self.turns_opened += 1

    async def call(self, name, arguments, *, conversation_id):  # noqa: ANN001
        self.calls.append((name, dict(arguments), conversation_id))
        if self.raises is not None:
            raise self.raises
        return dict(self.answer)

    async def resolve_confirmation(self, action_id, text):  # noqa: ANN001
        self.confirmations.append((action_id, text))
        return {"disposition": "deny", "executed": False, "action_id": action_id}


def action(capability: str = "memory_search", arguments: dict | None = None, turn_id: str | None = "turn-1") -> ActionRequest:
    return ActionRequest("mact_" + "a" * 32, capability, {"query": "dentiste"} if arguments is None else arguments,
                         NOW + timedelta(seconds=20), NOW, turn_id)


def executor(router: FakeRouter) -> tuple[LocalCapabilityExecutor, Journal]:
    journal = Journal()
    return LocalCapabilityExecutor(router, emit=journal), journal


# ---------------------------------------------------------------------- le manifeste


def test_the_manifest_is_the_explicit_read_only_allowlist():
    [descriptor] = executor(FakeRouter())[0].manifest()
    assert descriptor.name == "memory_search" and descriptor.side_effect is SideEffect.READ
    assert [c.action for c in ALLOWLIST] == ["memory_search"]
    for capability in ALLOWLIST:  # PM-D4 amendée : seulement des actions READ_ONLY du routeur natif
        assert POLICIES[capability.action].impact is ActionImpact.READ_ONLY and not POLICIES[capability.action].confirm
    schema = descriptor.input_schema
    assert schema["required"] == ["query"] and schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"query", "limit"}
    # Ce que l'exemple promet est la forme que le routeur rend (`SearchOutcome.to_payload`).
    assert set(descriptor.output_example) == {"items", "degraded", "calls_left"}
    assert set(descriptor.output_example["items"][0]) == {"id", "title", "text", "level", "retention", "source",
                                                          "revision", "why"}
    # Le descripteur passe le contrat client (bornes du fil) et l'aller-retour JSON de l'enregistrement.
    wire = json.loads(json.dumps(descriptor.to_payload()))
    assert CapabilityDescriptor.from_payload(wire) == descriptor
    assert not {"calendar_list", "calendar_get", "drive_search", "drive_get", "drive_read"} & {
        c.descriptor.name for c in ALLOWLIST}


def test_without_memory_in_core_nothing_is_advertised():
    assert executor(FakeRouter(memory=False))[0].manifest() == ()


def test_the_registration_body_carries_the_manifest():
    from jarvis.domain.symphonia_assistant import ClientIdentity, Platform

    manifest = executor(FakeRouter())[0].manifest()
    body = SessionRegistration(ClientIdentity("jarvis", "0.2.0", "jvi_0123456789abcdef", Platform.LINUX), 60,
                               manifest).to_payload()
    assert [c["name"] for c in body["capabilities"]] == ["memory_search"]
    assert body["capabilities"][0]["side_effect"] == "read" and body["capabilities"][0]["timeout_seconds"] == 20


# ---------------------------------------------------------------------- exécution


async def test_an_allowed_action_runs_through_the_router_and_answers_its_typed_result():
    router = FakeRouter()
    run, _ = executor(router)
    result = await run.execute(action(arguments={"query": "  dentiste ", "limit": 3}))
    assert result.status is ActionStatus.OK and result.error is None
    assert result.result == {"items": router.answer["items"], "degraded": [], "calls_left": 2}
    assert router.calls == [("memory_search", {"query": "dentiste", "limit": 3}, None)]


@pytest.mark.parametrize("name", ["calendar_list", "drive_read", "shell", "memory_append"])
async def test_a_name_outside_the_allowlist_never_reaches_the_router(name):
    router = FakeRouter()
    result = await executor(router)[0].execute(action(capability=name))
    assert (result.status, result.error.code) == (ActionStatus.UNAVAILABLE, CODE_UNKNOWN) and router.calls == []


async def test_memory_search_is_unavailable_when_core_lost_its_memory():
    router = FakeRouter(memory=False)
    result = await executor(router)[0].execute(action())
    assert result.status is ActionStatus.UNAVAILABLE and router.calls == []


@pytest.mark.parametrize("arguments", [{}, {"query": ""}, {"query": "   "}, {"query": 3}, {"query": "x", "limit": 9},
                                       {"query": "x", "limit": True}, {"query": "x", "path": "/etc"}])
async def test_arguments_outside_the_contract_never_reach_the_router(arguments):
    router = FakeRouter()
    result = await executor(router)[0].execute(action(arguments=arguments))
    assert (result.status, result.error.code) == (ActionStatus.ERROR, CODE_INVALID_ARGUMENTS) and router.calls == []


async def test_a_confirmation_is_never_granted_remotely_and_the_pending_one_is_withdrawn():
    router = FakeRouter({"disposition": "confirm", "executed": False, "action": "memory_search", "action_id": "p-1"})
    result = await executor(router)[0].execute(action())
    assert (result.status, result.error.code) == (ActionStatus.DENIED, CODE_CONFIRMATION_REQUIRED)
    assert router.confirmations == [("p-1", "non")]  # rien ne reste exécutable par un « oui » ultérieur


@pytest.mark.parametrize("answer, status, code", [
    ({"disposition": "clarify", "executed": False}, ActionStatus.DENIED, CODE_CLARIFY),
    ({"disposition": "deny", "executed": False, "message": "Non."}, ActionStatus.DENIED, CODE_DENIED),
    ({"disposition": "deny", "executed": False, "code": "memory_unavailable", "message": "Pas de mémoire."},
     ActionStatus.UNAVAILABLE, "memory_unavailable"),
])
async def test_the_local_policy_decides_and_its_refusal_is_typed(answer, status, code):
    result = await executor(FakeRouter(answer))[0].execute(action())
    assert (result.status, result.error.code) == (status, code)
    if "message" in answer:
        assert result.error.message == answer["message"]


@pytest.mark.parametrize("raised, status, code", [
    (MemoryToolBudgetError(), ActionStatus.DENIED, BUDGET_CODE),
    (MemoryStoreError(MemoryErrorCode.SCOPE_DENIED, "scope"), ActionStatus.DENIED, "memory_scope_denied"),
    (MemoryStoreError(MemoryErrorCode.UNAVAILABLE, "busy"), ActionStatus.UNAVAILABLE, "memory_unavailable"),
    (MemoryStoreError(MemoryErrorCode.NOT_FOUND, "gone"), ActionStatus.ERROR, "memory_not_found"),
    (ValueError("query has no searchable word"), ActionStatus.ERROR, CODE_INVALID_ARGUMENTS),
])
async def test_each_router_failure_keeps_its_own_code(raised, status, code):
    router = FakeRouter()
    router.raises = raised
    result = await executor(router)[0].execute(action())
    assert (result.status, result.error.code) == (status, code)
    if isinstance(raised, ValueError):
        assert "no searchable word" in result.error.message


async def test_a_defect_is_an_error_with_its_type_and_is_journaled():
    router = FakeRouter()
    router.raises = RuntimeError("boom /secret/path")
    run, journal = executor(router)
    result = await run.execute(action())
    assert (result.status, result.error.code) == (ActionStatus.ERROR, CODE_FAILED)
    assert "RuntimeError" in result.error.message and "/secret/path" not in result.error.message
    assert journal.rows == [("action.failed", "error", {"action_id": "mact_" + "a" * 32, "capability": "memory_search",
                                                        "exception_type": "RuntimeError"})]


async def test_a_cancellation_propagates():
    router = FakeRouter()
    router.raises = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await executor(router)[0].execute(action())


async def test_each_new_pa_turn_opens_a_new_memory_budget_once():
    router = FakeRouter()
    run, _ = executor(router)
    for turn in ("t1", "t1", "t2", "t2", "t1"):
        await run.execute(action(turn_id=turn))
    assert router.turns_opened == 3


# ---------------------------------------------------------------------- le vrai routeur


async def test_the_real_router_runs_memory_search_through_the_brain_memory_tools(tmp_path):
    from jarvis.core.v2_app import JarvisCoreApplication
    from tests.unit.test_memory_routes import wiring_with_notes

    wiring, _ = await wiring_with_notes(tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "core", memory=wiring)
    await core.start()
    try:
        assert core.tools.memory_available is True
        run, _ = executor(core.tools)
        assert [d.name for d in run.manifest()] == ["memory_search"]
        found = await run.execute(action(arguments={"query": "budget Atlas"}))
        clarified = await run.execute(action(arguments={"query": "le la"}))  # aucun mot cherchable
        outcomes = [await run.execute(action(arguments={"query": "budget Atlas"})) for _ in range(2)]
        next_turn = await run.execute(action(arguments={"query": "budget Atlas"}, turn_id="turn-2"))
    finally:
        await core.stop()

    assert found.status is ActionStatus.OK and found.result["items"][0]["title"] == "Budget Atlas"
    assert "42 000 euros" in found.result["items"][0]["text"] and found.result["calls_left"] == 2
    assert (clarified.status, clarified.error.code) == (ActionStatus.ERROR, CODE_INVALID_ARGUMENTS)
    # Budget du cerveau : 3 appels par tour (la requête vide en a compté un), puis refus ; un tour neuf le rouvre.
    assert outcomes[0].status is ActionStatus.OK
    assert (outcomes[1].status, outcomes[1].error.code) == (ActionStatus.DENIED, BUDGET_CODE)
    assert next_turn.status is ActionStatus.OK


async def test_core_without_memory_advertises_nothing(tmp_path):
    from jarvis.core.v2_app import JarvisCoreApplication

    core = JarvisCoreApplication(data_root=tmp_path / "core")
    assert core.tools.memory_available is False and executor(core.tools)[0].manifest() == ()
    answer = await core.tools.call("memory_search", {"query": "x"}, conversation_id=None)
    assert answer["disposition"] == "deny" and answer["code"] == "memory_unavailable"
