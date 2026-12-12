"""Maestro dit le résultat d'un lancement automatique du Board (Slice 17 agent-delegation-module-v1).

Contrat Symphonia `maestro-interface.md` § 6.5.3 : l'annonce `auto_launch_outcome` (fixture copiée à l'octet) est un
texte déjà écrit pour être DIT, sans `interrupt` : Maestro le dit comme un compte rendu de mission, après sa phrase et
après le tour en vol, jamais comme un tour de la personne.
"""

from __future__ import annotations

import asyncio

import jarvis.domain.symphonia_assistant as sa
from tests.unit.test_symphonia_assistant_contract import load
from tests.unit.test_symphonia_brain_backend import (  # noqa: F401 - `symphonia` est une fixture
    backend_for,
    connected,
    dispatches,
    symphonia,
)

FIXTURE = "actions_poll_response_auto_launch_outcome.json"


def test_the_symphonia_fixture_reads_as_a_spoken_non_interrupting_outcome():
    [item] = sa.ActionsPoll.from_payload(load(FIXTURE)).announcements
    assert item.kind == "auto_launch_outcome"
    assert item.interrupt is False and "interrupt" not in item.to_payload()
    assert item.source is not None and item.source.kind == "board_session"
    assert item.content.strip()


async def test_the_outcome_is_said_as_written_like_a_mission_report(symphonia, tmp_path):  # noqa: F811
    [wire] = load(FIXTURE)["announcements"]
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.queue_announcement(wire["content"], kind=wire["kind"], source=wire["source"])
        notices = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    [notice] = notices
    assert notice["text"] == wire["content"] and notice["kind"] == "result"
    assert not str(notice.get("work_id") or "").startswith(("event_interrupt:", "question_opened:"))
    assert wire["content"] not in repr(journal.rows)  # jamais le texte au journal
    assert dispatches(symphonia) == []  # jamais un tour
