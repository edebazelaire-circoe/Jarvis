"""Face client des cerveaux de Maestro (`jarvis/domain/maestro_brains.py`).

Les fixtures de `tests/fixtures/maestro_brains/` sont les copies conformes de celles du dépôt Symphonia (même chemin),
validées là-bas par `tests/AgentFactory/test_maestro_brain_contracts.py` contre `docs/concepts/maestro-brains.md`.
Ces tests tiennent la lecture des quatre rôles, des publications de Speech (et leur coexistence avec les annonces
historiques), l'aller-retour des observations de la voix, et le refus des cas invalides.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jarvis.domain import maestro_brains as mb
from jarvis.domain import symphonia_assistant as sa

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_the_brains_read_maps_each_role_to_its_graph_node() -> None:
    snapshot = mb.BrainsSnapshot.from_payload(load("brains_read.json"))
    assert [item.role for item in snapshot.brains] == ["voice", "speech", "task", "ui"]
    assert snapshot.by_graph_id("luna").role == "speech" and snapshot.by_graph_id("core").agent_key == "alfred_2"
    assert snapshot.by_graph_id("voice").state == "client_owned"
    assert not snapshot.by_graph_id("tool_brain").runs and snapshot.by_graph_id("tool_brain").fallback == "no_ui_brain"
    assert snapshot.by_graph_id("luna").last_activity.event == "maestro_brain.completed"
    assert [agent.agent_key for agent in snapshot.eligible_agents if not agent.enabled] == ["old_helper"]


def test_every_state_fixture_parses() -> None:
    states = {name: mb.BrainBinding.from_payload(payload) for name, payload in load("brain_states.json").items()}
    assert {item.state for item in states.values()} == mb.BRAIN_STATES
    assert states["unavailable_agent_disabled"].degraded_reason == "agent_disabled"
    # Issue I-06: Speech's second required wake (`maestro.ui.failed.v1`) has its own readiness reason.
    failures = states["unavailable_ui_failures_not_subscribed"]
    assert failures.degraded_reason == "ui_failures_not_subscribed" and failures.fallback == "legacy_announcements"
    assert mb.BrainBinding.from_payload(load("brain_update_response.json")["brain"]).runs


def test_speech_publications_and_legacy_announcements_coexist_on_the_poll() -> None:
    poll = load("actions_poll_with_publications.json")
    speech = [mb.SpeechAnnouncement.from_payload(item) for item in poll["announcements"]
              if mb.is_speech_announcement(item)]
    assert [item.publication.mode for item in speech] == ["silent_context", "speak"]
    legacy = [item for item in poll["announcements"] if not mb.is_speech_announcement(item)]
    assert sa.Announcement.from_payload(legacy[0]).kind == "delegated_mission_report"
    # Slice 03: the poll reads the Speech publications on their own (`publications`), never as prose to speak; the
    # closed historical `Announcement` still refuses them, so a publication can never reach the legacy spoken path.
    parsed = sa.ActionsPoll.from_payload(poll)
    assert parsed.rejected_announcements == 0 and [item.kind for item in parsed.announcements] == [
        "delegated_mission_report"]
    assert [item.publication.candidate_id for item in parsed.publications] == [
        "cand-dentist-2026-12-08", "cand-mission-notes-done"]
    with pytest.raises(sa.WireError):
        sa.Announcement.from_payload(poll["announcements"][0])
    broken = {**poll, "announcements": [{**poll["announcements"][0], "publication": {"mode": "ignore"}}]}
    assert sa.ActionsPoll.from_payload(broken).rejected_announcements == 1  # an invalid publication is dropped alone


def test_verbatim_and_corrections_are_carried() -> None:
    items = load("announcements.json")
    verbatim = mb.SpeechAnnouncement.from_payload(items["speak_verbatim"])
    assert verbatim.publication.verbatim and verbatim.publication.text == items["speak_verbatim"]["content"]
    correction = mb.SpeechAnnouncement.from_payload(items["superseding_correction"])
    assert correction.publication.supersedes == ("cand-dentist-2026-12-08",)
    silent = mb.SpeechAnnouncement.from_payload(items["silent_context"])
    assert silent.publication.text is None and silent.publication.already_known_by_user is True


def test_voice_observations_round_trip_and_build_the_request() -> None:
    observations = tuple(mb.VoiceObservation.from_payload(payload) for payload in load("voice_observations.json").values())
    assert [item.to_payload() for item in observations] == list(load("voice_observations.json").values())
    assert mb.observations_request(observations) == load("voice_observations_request.json")


_PARSERS = {
    "announcement": mb.SpeechAnnouncement.from_payload,
    "observation": mb.VoiceObservation.from_payload,
    "brain": mb.BrainBinding.from_payload,
    "activity": mb.BrainActivity.from_payload,
}


@pytest.mark.parametrize("case", [case for case in load("invalid_cases.json") if case["kind"] in _PARSERS],
                         ids=lambda case: case["case"])
def test_invalid_cases_are_refused(case) -> None:
    with pytest.raises(sa.WireError):
        _PARSERS[case["kind"]](case["payload"])
