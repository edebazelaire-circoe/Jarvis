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


# ---------------------------------------------------------------------------------------------------------
# « Speech pour tout » (`maestro-speech-owns-voice`, Slice 01) : les mêmes fixtures que Symphonia, le même refus.
# ---------------------------------------------------------------------------------------------------------
def test_task_report_fixtures_parse() -> None:
    reports = {name: mb.TaskReport.from_payload(item["payload"]) for name, item in load("task_reports.json").items()}
    assert {item.status for item in reports.values()} == mb.TASK_STATUSES
    assert {item.trigger for item in reports.values()} == mb.TASK_TRIGGERS
    assert reports["progress"].progress_seq == 1 and reports["direct_turn"].root_id == ""
    assert reports["direct_turn"].request_label and reports["delegated_mission_wake"].request_label == ""


def test_speech_query_fixtures_parse_and_a_query_turn_never_reports() -> None:
    data = load("speech_queries.json")
    assert [mb.SpeechQuery.from_payload(item).query_id for item in data["queries"].values()]
    answers = {name: mb.SpeechQueryAnswer.from_payload(item) for name, item in data["answers"].items()}
    assert {item.status for item in answers.values()} == {"answered", "pending", "refused"}
    assert {mb.TaskAnswered.from_payload(item["payload"]).status for item in data["late_answers"].values()} == {
        "answered", "failed"}
    assert mb.emits_task_report("direct_turn") and not mb.emits_task_report("speech_query")


def test_activity_marks_fixtures_parse_and_v1_activity_has_none() -> None:
    activities = [mb.BrainActivity.from_payload(item) for item in load("brain_activity_marks.json")]
    assert {mark for item in activities for mark in item.marks} == {"T3", "T3p", "T4", "T5"}
    assert {item.reason_code or item.error_code for item in activities} >= {mb.SPEECH_DEADLINE}
    assert all(not mb.BrainActivity.from_payload(item).marks for item in load("brain_activity.json"))
    assert set(mb.MARK_OWNERS) == set(mb.LATENCY_MARKS)


def test_speech_settings_and_graph_states_parse() -> None:
    fixture = load("speech_settings.json")
    assert mb.parse_speech_settings(fixture["defaults"]) == mb.SPEECH_SETTING_DEFAULTS
    assert mb.parse_speech_settings(fixture["explicit"])["task_query_max_per_wake"] == 0
    explicit = mb.parse_speech_settings(fixture["explicit"])
    assert (explicit["run_model"], explicit["run_reasoning"]) == ("opus-5.5-claude", "balanced")
    defaults = mb.parse_speech_settings(fixture["defaults"])
    assert (defaults["run_model"], defaults["run_reasoning"]) == ("sonnet-5.5-claude", "rapid")
    for bad in ({"run_model": ""}, {"run_model": 5}, {"run_reasoning": None}, {"run_model": "x" * 81}):
        with pytest.raises(mb.WireError):
            mb.parse_speech_settings(bad)
    for key, (low, high) in fixture["bounds"].items():
        assert mb.SPEECH_SETTING_RANGES[key] == (low, high)
    assert set(mb.ROLE_SETTING_KEYS["speech"]) == set(mb.SPEECH_SETTING_DEFAULTS)
    graphs = load("maestro_graph_states.json")
    for payload in graphs.values():
        mb.validate_graph_state(payload)
    bound = {e["kind"]: (e["from"], e["to"], e["fallback"]) for e in graphs["speech_bound"]["edges"]}
    # S12 (G3) : le PA ne parle jamais à la voix : ni `direct_answer` (retiré du contrat partagé), ni repli quand Speech est liée.
    assert "direct_answer" not in bound and "legacy_speech" not in bound and "direct_answer" not in mb.GRAPH_EDGE_KINDS


def test_the_deadline_fallback_publication_parses_and_v1_publications_have_none() -> None:
    data = load("speech_fallback.json")
    fallback = mb.SpeechAnnouncement.from_payload(data["announcement"])
    assert fallback.publication.fallback == "speech_deadline" and fallback.publication.mode == "speak"
    assert all(mb.SpeechAnnouncement.from_payload(item).publication.fallback is None
               for item in load("announcements.json").values() if mb.is_speech_announcement(item))


def _candidate_as_announcement(payload: dict) -> dict:
    publication = {key: value for key, value in payload.items() if key not in ("publication", "text")}
    mode = "speak" if payload["publication"] == "SPEAK" else "silent_context"
    content = payload.get("text") or "\n".join([payload["subject"], *(f"- {fact}" for fact in payload["facts"])])
    return {"announcement_id": "mann_0123456789abcdef0123456789abcdef", "kind": "speech_publication",
            "content": content, "created_at": "2026-12-10T09:30:24Z", "publication": {"mode": mode, **publication}}


_SLICE01_PARSERS = {
    "task_report": lambda case: mb.TaskReport.from_payload(case["payload"]),
    "query": lambda case: mb.SpeechQuery.from_payload(case["payload"]),
    "answer": lambda case: mb.SpeechQueryAnswer.from_payload(case["payload"]),
    "late_answer": lambda case: mb.TaskAnswered.from_payload(case["payload"]),
    "activity": lambda case: mb.BrainActivity.from_payload(case["payload"]),
    "graph": lambda case: mb.validate_graph_state(case["payload"]),
    "candidate": lambda case: mb.SpeechAnnouncement.from_payload(_candidate_as_announcement(case["payload"])),
    "announcement": lambda case: mb.SpeechAnnouncement.from_payload(case["payload"]),
    "settings": lambda case: mb.parse_speech_settings(case["payload"]),
}


def test_every_new_shape_has_a_refused_fixture() -> None:
    assert {case["kind"] for case in load("speech_contracts_invalid_cases.json")} == set(_SLICE01_PARSERS)


@pytest.mark.parametrize("case", load("speech_contracts_invalid_cases.json"), ids=lambda case: case["case"])
def test_slice01_invalid_cases_are_refused(case) -> None:
    with pytest.raises(sa.WireError):
        _SLICE01_PARSERS[case["kind"]](case)
