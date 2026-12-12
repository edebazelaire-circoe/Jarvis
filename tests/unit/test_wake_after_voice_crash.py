"""« Hey Jarvis » rouvre la voix après un crash de Voice (séance du 2026-12-12, lancement 12:12:02 UTC).

Après le plantage, Maestro se mettait en veille et chaque réveil échouait : la
réservation Live d'une Voix relancée butait sur `live_lease_held` (409) tant que
le reaper de Core ne parvenait pas à clore l'ancienne session. Ici, vrai Core et
vrai protocole HTTP local : l'ancienne Voix meurt en pleine séance (fermeture
incertaine), puis le réveil suivant réserve et lie sa nouvelle séance.
"""
from __future__ import annotations

import os

import pytest

from jarvis.domain.live_lifecycle import LiveCloseEvidence, LiveLifecycleState
from jarvis.protocol.client import CoreProtocolError
from jarvis.runtime.live_primary_owner import DurableLiveSessionOwner
from tests.unit.test_live_lifecycle_protocol import protocol  # noqa: F401


# Ce pid avec une autre heure de création : un processus Voix qui n'existe plus.
DEAD_VOICE = f"voice-crashed@{os.getpid()}:1"


async def test_hey_jarvis_reopens_the_voice_after_a_voice_crash(protocol):
    core, client = protocol
    await core.live_reaper.stop()  # tours du reaper pilotés par le test
    conversation = (await core.conversations.create()).id

    # La Voix d'origine : séance Live active, registre vocal lié.
    crashed = DurableLiveSessionOwner(client, "crashed-session", owner_incarnation_id=DEAD_VOICE)
    await crashed.reserve()
    await crashed.before_start_send()
    await crashed.session_started("provider-crashed")
    assert (await client.bind_voice_session(conversation, "crashed-session"))["result"]["disposition"] == "applied"
    await core.live_reaper.run_once()  # Core voit la séance de son propriétaire primaire

    # Le plantage : fermeture déclarée incertaine, puis le processus disparaît.
    await crashed.mark_unknown("error_close_unconfirmed")
    await crashed.close()

    # Avant la reprise par Core, un réveil butait sur le bail (le symptôme du 12-12).
    wake = DurableLiveSessionOwner(client, "wake-session")
    with pytest.raises(CoreProtocolError, match="live_lease_held"):
        await wake.reserve()

    # Un tour du reaper suffit : le processus primaire n'existe plus.
    await core.live_reaper.run_once()
    await core.live_reaper.run_once()
    closed = await core.live_lifecycle.status("crashed-session")
    assert closed.state is LiveLifecycleState.STOPPED
    assert closed.close_evidence is LiveCloseEvidence.OWNER_PROCESS_EXITED

    # « Hey Jarvis » : la Voix relancée réserve sa séance et lie son registre.
    wake = DurableLiveSessionOwner(client, "wake-session")
    try:
        record = await wake.reserve()
        assert record.state is LiveLifecycleState.STARTING
        await wake.before_start_send()
        await wake.session_started("provider-wake")
        bound = await client.bind_voice_session(conversation, "wake-session")
        assert bound["result"]["disposition"] == "applied"
        assert bound["session_id"] == "wake-session"
    finally:
        await wake.close()
