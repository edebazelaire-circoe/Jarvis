"""Une Voix relancée après un crash reprend la main (2026-12-10 et 2026-12-12).

- 12-10 : le cycle de vie Live était soldé, mais le registre vocal de Core
  gardait l'ancienne séance ouverte ; la liaison suivante était refusée
  (`voice_state_close_required`) jusqu'à ce que le Human quitte Maestro.
- 12-12 : le reaper de Core tenait le bail, son rattachement au fournisseur
  échouait (`WSServerHandshakeError`), et chaque réservation de la Voix
  relancée butait sur `live_lease_held` (409).
"""
from __future__ import annotations

import pytest

from jarvis.adapters.jsonl_history import JsonlHistoryStore
from jarvis.adapters.process_tree import make_process_ref, ref_alive
from jarvis.adapters.sqlite_state import SQLiteStateRepository
from jarvis.core.v2_services import ConversationService
from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.domain.live_lifecycle import (
    LiveCloseEvidence, LiveLifecycleConflict, LiveLifecycleState, incarnation_process_ref, primary_incarnation_id,
)
from jarvis.runtime.live_primary_owner import DurableLiveSessionOwner
from tests.unit.test_live_lifecycle_lease import bound_active, opened, reserve
from tests.unit.test_live_lifecycle_reaper import FakeCloser, watchdog


class Journal:
    def __init__(self) -> None:
        self.kinds: list[str] = []

    def emit(self, kind, _message, *, level="info", data=None):
        self.kinds.append(kind)


# -- identité du processus primaire ------------------------------------------------


def test_primary_incarnation_carries_a_process_ref_core_can_parse():
    ref = make_process_ref(__import__("os").getpid())
    incarnation = primary_incarnation_id(ref, "token")
    assert incarnation == f"voice-token@{ref}"
    assert incarnation_process_ref(incarnation) == ref
    assert ref_alive(incarnation_process_ref(incarnation))
    # Formes qui ne prouvent rien : historique, reaper, référence absente ou abîmée.
    assert primary_incarnation_id(None, "token") == "voice-token"
    for value in ("voice-token", "watchdog", "reaper-x@12:3", "voice-x@abc:1", "voice-x@12:", None):
        assert incarnation_process_ref(value) is None


def test_the_voice_owner_identity_names_its_own_process():
    owner = DurableLiveSessionOwner(core=None, session_id="session")
    ref = incarnation_process_ref(owner.owner_incarnation_id)
    assert ref is not None and ref_alive(ref)


# -- reaper : le processus primaire est mort ------------------------------------------


DEAD = "voice-old@4242:1"


async def crashed_primary(service, owner=DEAD):
    """La Voix déclare sa fermeture incertaine puis meurt, comme le 12-12 à 12:14:35."""

    record = await bound_active(service, owner=owner)
    return await service.transition("session-a", owner, record.owner_epoch, record.revision,
                                    LiveLifecycleState.UNKNOWN_REAP_REQUIRED, "error_close_unconfirmed")


async def test_reaper_closes_for_real_when_the_primary_process_has_exited(tmp_path):
    repo, service = await opened(tmp_path / "state.sqlite")
    journal = Journal()
    try:
        record = await bound_active(service, owner=DEAD)
        reaper = watchdog(service, FakeCloser([ConnectionError("WSServerHandshakeError")] * 5))
        reaper.diagnostics = journal
        alive = {"4242:1": True}
        reaper.process_ref_alive = lambda ref: alive[ref]
        await reaper.run_once()  # vue pendant la séance : identité primaire retenue
        await service.transition("session-a", DEAD, record.owner_epoch, record.revision,
                                 LiveLifecycleState.UNKNOWN_REAP_REQUIRED, "error_close_unconfirmed")
        # Encore vivant au moment de la prise : le reaper tente le fournisseur, sans conclure.
        await reaper.run_once()
        claimed = await service.status("session-a")
        assert claimed.owner_kind.value == "reaper" and claimed.state is not LiveLifecycleState.STOPPED
        # Le processus sort (code 2) : la session est close au tour suivant, sans attendre l'heure.
        alive["4242:1"] = False
        await reaper.run_once()
        stopped = await service.status("session-a")
        assert stopped.state is LiveLifecycleState.STOPPED
        assert stopped.close_evidence is LiveCloseEvidence.OWNER_PROCESS_EXITED
        assert stopped.close_reason == "owner_process_exited" and not stopped.provider_usage_final
        assert "live.reaper.owner_exited" in journal.kinds
        # La Voix relancée réserve aussitôt au lieu de buter sur live_lease_held.
        fresh = await reserve(service, "session-b", "voice-new", at=service.clock.now())
        assert fresh.state is LiveLifecycleState.STARTING
    finally:
        await repo.close()


async def test_a_living_or_unprovable_primary_never_closes_the_session(tmp_path):
    for owner, alive in ((DEAD, True), ("owner-legacy", False)):
        repo, service = await opened(tmp_path / f"{owner.replace('@', '_').replace(':', '_')}.sqlite")
        try:
            await crashed_primary(service, owner)
            reaper = watchdog(service, FakeCloser([ConnectionError()] * 5))
            reaper.process_ref_alive = lambda _ref, alive=alive: alive
            await reaper.run_once()
            await reaper.run_once()
            assert (await service.status("session-a")).state is not LiveLifecycleState.STOPPED
            with pytest.raises(LiveLifecycleConflict, match="live_lease_held"):
                await reserve(service, "session-b", "voice-new", at=service.clock.now())
        finally:
            await repo.close()


async def test_owner_exit_evidence_cannot_carry_final_usage(tmp_path):
    repo, service = await opened(tmp_path / "state.sqlite")
    try:
        record = await crashed_primary(service)
        claimed = await service.claim_reap("session-a", "watchdog", record.revision)
        with pytest.raises(LiveLifecycleConflict):
            await service.finalize("session-a", "watchdog", claimed.owner_epoch, claimed.revision,
                                   claimed.provider_session_id, claimed.active_seconds, 3.0,
                                   "owner_process_exited", LiveCloseEvidence.OWNER_PROCESS_EXITED)
    finally:
        await repo.close()


# -- registre vocal : séance ouverte par une Voix tombée -------------------------------


@pytest.fixture
async def ledger_parts(tmp_path):
    state = SQLiteStateRepository(tmp_path / "state.db")
    await state.initialize()
    conversations = ConversationService(state, JsonlHistoryStore(tmp_path / "history"))
    conversation = (await conversations.create()).id
    yield conversations, conversation
    await state.close()


async def _crashed_voice_session(ledger, conversation):
    """Une séance liée puis abandonnée sans STOPPING/STOPPED (le processus est mort)."""

    from tests.unit.test_voice_evidence_backlog import event
    from jarvis.domain.voice_events import FrontendLifecycleChanged
    from jarvis.domain.voice_event_codec import encode_voice_event
    from jarvis.domain.voice_frontend import FrontendState
    from dataclasses import replace
    await ledger.bind_session(conversation, "voice-session")
    events = [encode_voice_event(replace(event(FrontendLifecycleChanged(state), output=None), sequence=index + 1))
              for index, state in enumerate((FrontendState.STARTING, FrontendState.ACTIVE))]
    await ledger.ingest(conversation, "voice-session", events)


async def test_bind_settles_the_crashed_session_when_core_proves_its_live_stop(ledger_parts):
    conversations, conversation = ledger_parts
    asked = []

    async def stopped(session_id):
        asked.append(session_id)
        return True

    ledger = VoiceLedgerService(conversations, live_session_stopped=stopped)
    await _crashed_voice_session(ledger, conversation)
    result = await ledger.bind_session(conversation, "next-session")
    assert result["result"]["disposition"] == "applied"
    assert asked == ["voice-session"] and result["session_id"] == "next-session"


@pytest.mark.parametrize("proof", ["unproven", "unreadable", "absent"])
async def test_bind_stays_refused_without_core_proof(ledger_parts, proof):
    conversations, conversation = ledger_parts

    async def stopped(_session_id):
        if proof == "unreadable":
            raise OSError("disk")
        return False

    ledger = VoiceLedgerService(conversations, live_session_stopped=None if proof == "absent" else stopped)
    await _crashed_voice_session(ledger, conversation)
    result = await ledger.bind_session(conversation, "next-session")
    assert result["result"]["code"] == "voice_state_close_required"
