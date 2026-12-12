"""Le `voice_context` de l'enregistrement (Slice 11 de `maestro-speech-owns-voice`, design 06 § 2 et 5).

Le contrat vient de Symphonia (`app/AgentFactory/maestro/voice_recap.py`) : la fixture `voice_recap.json` est une copie à
l'octet ; le miroir (`VoiceRecap`) doit accepter exactement ce qu'il accepte, borner et refuser le reste ; un contexte
refusé ne coûte jamais la connexion, seulement l'accueil informé.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from jarvis.domain.symphonia_assistant import (MAX_VOICE_CONTEXT_BYTES, AssistantIdentity, MaestroSession,
                                               RegistrationResponse, VoiceRecap, WireError)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains" / "voice_recap.json"
CASES = json.loads(FIXTURE.read_text("utf-8"))
RAISED = CASES["voice_context_with_raised_note"]
MINIMAL = CASES["voice_context_minimal"]


def registration(**extra) -> dict:
    now = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)
    session = MaestroSession("mae_" + "a" * 32, "live", 60, now + timedelta(seconds=60), now, (), (), None)
    base = RegistrationResponse(session, AssistantIdentity("alfred", "Alfred", "enabled")).to_payload()
    return {**base, **extra}


def test_both_symphonia_fixture_cases_are_accepted_and_round_trip() -> None:
    for case in (RAISED, MINIMAL):
        recap = VoiceRecap.from_payload(case)
        assert recap.to_payload() == case
    recap = VoiceRecap.from_payload(RAISED)
    assert recap.raised_note_ids == ("dentiste",) and recap.text.startswith("Contexte d'ouverture")


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(schema="maestro.voice_context.v2"),
    lambda c: c.update(generated_at="2026-12-12 14:00:00"),
    lambda c: c.update(text=""),
    lambda c: c.update(text="é" * (MAX_VOICE_CONTEXT_BYTES // 2 + 1)),  # accents : octets, pas caractères
    lambda c: c.update(note_ids=["a", "a"]),
    lambda c: c.update(note_ids=[f"n{i}" for i in range(9)]),
    lambda c: c.update(raised_note_ids=["inconnue"]),
    lambda c: c.update(note_ids=["bad id"]),
    lambda c: c.update(extra=1),
    lambda c: c.pop("text"),
    lambda c: c.update(note_ids="dentiste"),
])
def test_what_symphonia_would_refuse_is_refused_here_too(mutation) -> None:
    case = json.loads(json.dumps(RAISED))
    mutation(case)
    with pytest.raises(WireError):
        VoiceRecap.from_payload(case)


def test_the_text_may_be_exactly_the_byte_bound_and_no_more() -> None:
    at_bound = {**MINIMAL, "text": "é" * (MAX_VOICE_CONTEXT_BYTES // 2)}
    assert len(VoiceRecap.from_payload(at_bound).text.encode()) == MAX_VOICE_CONTEXT_BYTES


def test_a_registration_without_a_voice_context_is_the_old_response() -> None:
    response = RegistrationResponse.from_payload(registration())
    assert response.voice_context is None and response.voice_context_rejected is None
    assert "voice_context" not in response.to_payload()


def test_a_registration_with_a_voice_context_carries_it() -> None:
    response = RegistrationResponse.from_payload(registration(voice_context=RAISED))
    assert response.voice_context == VoiceRecap.from_payload(RAISED)
    assert response.to_payload()["voice_context"] == RAISED


def test_a_voice_context_outside_the_contract_costs_the_recap_not_the_registration() -> None:
    response = RegistrationResponse.from_payload(registration(voice_context={**RAISED, "text": ""}))
    assert response.voice_context is None and "text" in (response.voice_context_rejected or "")
    assert isinstance(response.session, MaestroSession) and isinstance(response.assistant, AssistantIdentity)
