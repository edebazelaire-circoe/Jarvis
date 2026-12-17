"""Maestro session review (`scripts/maestro_session_review.py`) on a trace built from real event shapes.

The fixture follows the shapes seen in the live session of 2026-12-16 (the person's words are anonymised): a delegation
whose answer is never said, one whose answer is cut by a barge-in at 0 ms, a long dictation the voice answered with
"Hum.", a cluster of word-by-word replies, lifecycle flips, a truncated append, and a Symphonia run journal joined by
turn id. One scenario, one assertion block per detector.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "maestro_session_review.py"
_spec = importlib.util.spec_from_file_location("maestro_session_review", SCRIPT)
review_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(review_module)

T0 = datetime(2026, 12, 16, 11, 0, 0, tzinfo=timezone.utc)
CONVERSATION, SESSION = "conv-1", "sess-1"
TURN_1, TURN_2 = "a" * 32, "b" * 32


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


def ev(seconds: float, kind: str, /, level: str = "info", **data) -> dict:
    return {"ts": at(seconds), "kind": kind, "level": level, "message": "", "data": data}


def cid(item: str) -> str:
    return f"live:{CONVERSATION}:{item}"


def delegation(start: float, item: str, *, chars: int, request_text: str | None = None) -> list[dict]:
    extra = {"request_text": request_text} if request_text is not None else {}
    return [
        ev(start, "voice.live.delegation", status="offered", session_id=SESSION, delegation_id=item, correlation_id=cid(item)),
        ev(start + 0.4, "voice.live.delegation", status="first_audio", session_id=SESSION, correlation_id=cid(item), first_audio_ms=400),
        ev(start + 0.5, "voice.live.delegation", status="brain_turn_submitted", session_id=SESSION, delegation_id=item,
           correlation_id=cid(item), request_chars=chars, submit_ms=500, **extra),
    ]


def pa_turn(start: float, item: str, turn_id: str, *, took: float, text: str | None = None, chars: int = 120) -> list[dict]:
    rows = [ev(start + 1.0, "core.brain.symphonia.turn_dispatched", correlation_id=cid(item), turn_id=turn_id, pa_agent_id="alfred-core"),
            ev(start + 1.0 + took, "core.brain.symphonia.turn_completed", correlation_id=cid(item), turn_id=turn_id, answer_chars=chars)]
    direct = {"answer_text": text} if text else {}
    rows.append(ev(start + 1.1 + took, "core.brain.symphonia.turn.direct_answer", correlation_id=cid(item), answer_chars=chars,
                   work_id=f"direct_answer:{cid(item)}", **direct))
    return rows


def speech(seconds: float, kind: str, item: str, *, speech_kind: str = "result", **data) -> dict:
    return ev(seconds, kind, speech_id=f"sp-{item}", correlation_id=cid(item), work_id=f"direct_answer:{cid(item)}", kind=speech_kind, **data)


def exchange(seconds: float, kind: str, user: str, voice: str, *, close: str = "user_spoke_again", delegated: bool = False, ids: list[str] | None = None,
             duration: int = 1500, first_audio: int | None = 300, **extra) -> dict:
    return ev(seconds, "voice.live.exchange", session_id=SESSION, kind=kind, close_reason=close, delegated=delegated, delegation_ids=ids or [],
              user_text=user, model_text=voice, user_chars=len(user), model_chars=len(voice), response_ms=200, first_audio_ms=first_audio,
              duration_ms=duration, **extra)


DICTATION = ("Note dans la liste que le panneau de gauche doit rester fermé par défaut, que la barre du haut doit afficher le nom du projet, "
             "et que le bouton de partage doit être déplacé en bas.")


def scenario() -> list[dict]:
    rows = [ev(0, "launcher.start"), ev(1, "live.lifecycle.bound", session_id=SESSION, state="starting"),
            ev(2, "voice.lifecycle.state", state="starting", code="voice_connecting", preference="sleep", problem=None),
            ev(3, "voice.live.session_config", session_id=SESSION, model="gpt-live-1.1", voice="cedar", turn_detection="provider_managed", instructions_chars=9000),
            ev(4, "voice.lifecycle.state", state="active", code=None, preference="sleep", problem=None),
            ev(9, "voice.lifecycle.state", state="sleep", code=None, preference="sleep", problem=None),
            ev(10, "voice.lifecycle.state", state="active", code=None, preference="sleep", problem=None)]
    # orb: thinking for 20 s while nothing is audible (D6), then listening
    rows += [ev(12, "voice.visual", requested="waiting", displayed="thinking", brain_working=True, brain_busy=True, user_voice=False, source="a>b"),
             ev(40, "voice.visual", requested="waiting", displayed="listening", brain_working=True, brain_busy=True, user_voice=True, source="c>d")]
    # delegation 1: request longer than what was carried (D13), answer produced, never queued, retired later (D1)
    rows += [ev(20, "voice.live.request_boundary", session_id=SESSION, decision="kept_over_model_speech", user_gap_s=0.4, stale_gap_s=8.0,
                chars=len(DICTATION), text=DICTATION, model_delta="Oui")]
    rows += delegation(21, "item_1", chars=40, request_text=DICTATION[:40])
    rows += pa_turn(21, "item_1", TURN_1, took=26, text="C'est lancé : je crée la carte.", chars=31)
    rows += [ev(160, "voice.speech.abandoned", level="warning", speech_id="sp-item_1", correlation_id=cid("item_1"), work_id=f"direct_answer:{cid('item_1')}",
                kind="result", reason="held_for_brain_timeout", status="expired", text="C'est lancé : je crée la carte."),
             ev(160, "voice.speech.expired", speech_id="sp-item_1", correlation_id=cid("item_1"), kind="result", reason="held_for_brain_timeout")]
    # delegation 2: well handled, progress point said, answer said, no Symphonia run journal (D10)
    rows += delegation(70, "item_2", chars=30, request_text="Fais le point sur le projet Alpha")
    rows += pa_turn(70, "item_2", "c" * 32, took=8, text="Le projet Alpha avance, trois cartes restent.", chars=47)
    rows += [ev(76, "core.brain.symphonia.progress.said", correlation_id=cid("item_2"), seq=1, n=1, chars=40, text="Je regarde les cartes du projet."),
             speech(79.5, "voice.speech.queued", "item_2"), speech(80, "voice.speech.started", "item_2"), speech(86, "voice.speech.completed", "item_2")]
    # delegation 3: answer started then cut by a barge-in after 0 ms (D1 second branch, D12)
    rows += delegation(100, "item_3", chars=25, request_text="Ouais")
    rows += pa_turn(100, "item_3", "d" * 32, took=5, text="Voilà.", chars=6)
    rows += [speech(106, "voice.speech.queued", "item_3"), speech(106.1, "voice.speech.started", "item_3"),
             speech(106.2, "voice.speech.interrupted", "item_3", status="interrupted", played_ms=0), ev(106.1, "voice.barge_in", played_ms=0, stop_latency_ms=60.0, reason="user_speech")]
    # cluster of word-by-word replies (D3) and a bare "Hum." to a long dictation (D2, D7)
    for index, (word, reply) in enumerate([("clique sur", "Juste"), ("le bouton", "pour vous"), ("je peux", "dire"), ("sélectionner", "la recherche")]):
        rows.append(exchange(120 + index, "reflex", word, reply))
    rows.append(exchange(200, "reflex", "Et puis aussi il faudrait que le menu se replie tout seul quand on clique ailleurs que dessus, ce serait plus propre.",
                         "Hum.", duration=9000))
    rows += [ev(130, "voice.live.speech_truncated", session_id=SESSION, channel="thinking", chunks=1, segments=3, dropped_bytes=742, speech_id="sp-item_2", delegation_id=None),
             ev(131, "core.brain.turn_slow", level="warning", correlation_id=cid("item_1"), budget_ms=8000),
             ev(140, "voice.live.turn_no_response", level="warning", session_id=SESSION, reason="person_resumed", waited_ms=4200, pending_user_chars=12),
             ev(141, "voice.live.turn_first_audio", session_id=SESSION, kind="chit_chat", delegated=False, speech_end_to_first_audio_ms=5200),
             ev(142, "voice.live.promise_guard", session_id=SESSION, promised="Je m'en occupe", request="x"),
             ev(250, "live.lifecycle.stopped", session_id=SESSION, state="stopped")]
    # the delegated exchanges (user words + voice acknowledgement)
    rows += [exchange(25, "delegated", DICTATION, "C'est très clair, je m'en occupe.", close="commentary", delegated=True, ids=["item_1"], duration=3000),
             exchange(101, "delegated", "Ouais", "Je regarde.", delegated=True, ids=["item_3"]),
             exchange(72, "delegated", "Fais le point sur le projet Alpha", "Je vérifie.", delegated=True, ids=["item_2"], started_ago_ms=3000, ended_ago_ms=1500, user_ended_ago_ms=2500)]
    return sorted(rows, key=lambda row: row["ts"])


def write_trace(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def write_run(root: Path, turn_id: str) -> None:
    """A Symphonia run journal in its real shape: passes with Slice 05 timing, a tool call, a rejected output, a final answer."""

    folder = root / "local_project" / "artifacts" / "agent-runs" / f"assistant-{turn_id}"
    folder.mkdir(parents=True)

    def row(seconds: float, event: str, **fields) -> dict:
        return {"event": event, "actor": "runtime", "at": at(seconds), **fields}

    lines = [
        row(23, "run_start", agent_id="alfred-core", mode="console"),
        row(23.2, "reasoning_profile_resolved", reasoning_profile={"requested": "rapid", "effective": "rapid", "provider_value": "low", "argv": ["--effort", "low"]}),
        row(23.3, "provider_conversation_event", provider_conversation={"event": "seam_opened", "identity": {"model_key": "opus-5.5-claude"}}),
        row(24, "model_call", step=1),
        row(32, "provider_pass_planned", step=1, provider_pass={"mode": "resume", "resume_bytes": 25000, "prompt_bytes": 0,
                                                                 "timing": {"wall_ms": 8000.0, "cli_ms": 5000.0, "outside_cli_ms": 3000.0, "prepare_ms": 1200.0}}),
        row(32.1, "provider_conversation_event", provider_conversation={"kind": "provider_conversation_resumed", "payload": {"model": "claude-sonnet-5-5"}}),
        row(33, "parsed", step=1, tool_calls=1, has_final_answer=False),
        row(33.5, "invalid_output_retry", step=1, reason_code="no_fence"),
        row(36, "tool_executed", step=1, tool="delegated_mission.create", ok=True, refusal_code=""),
        row(37, "model_call", step=2),
        row(44, "provider_pass_planned", step=2, provider_pass={"mode": "resume", "resume_bytes": 3000, "prompt_bytes": 0,
                                                                 "timing": {"wall_ms": 6000.0, "cli_ms": 2000.0, "outside_cli_ms": 4000.0, "prepare_ms": 900.0}}),
        row(45, "parsed", step=2, tool_calls=0, has_final_answer=True),
        row(46, "run_end", status="completed", steps=2),
    ]
    (folder / "events.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    (folder / "final_answer.md").write_text("C'est lancé : je crée la carte.\n", encoding="utf-8")


@pytest.fixture()
def result(tmp_path):
    root = tmp_path / "symphonia"
    write_run(root, TURN_1)
    (root / "logdir" / "observability" / "app-sessions").mkdir(parents=True)
    log = root / "logdir" / "observability" / "app-sessions" / "app_2026-12-16_105900_x.jsonl"
    log.write_text(json.dumps({"occurredAt": at(50), "severity": "warning", "channel": "WORKFLOW", "message": "slow thing"}) + "\n", encoding="utf-8")
    events = list(review_module.bench.read_events(write_trace(tmp_path / "trace.jsonl", scenario())))
    begin, end = review_module.bench.launch_window(events, -1)
    window = [e for e in events if e["_t"] >= begin]
    return review_module.review(window, window="test", window_end=window[-1]["_t"], symphonia=root, begin=begin)


def anomaly(result: dict, code: str) -> dict:
    return next(a for a in result["anomalies"] if a["id"] == code)


# ----------------------------------------------------------------------------- transcript


def test_person_words_are_reassembled_whole_and_the_delegation_carries_its_request(result):
    person = [row for row in result["transcript"] if row["lane"] == "PERSON"]
    assert any(DICTATION in row["text"] for row in person), "the whole dictation, not a fragment, is in the transcript"
    delegates = [row for row in result["transcript"] if row["lane"] == "DELEGATE"]
    assert delegates[0]["text"].startswith("request to the PA (40 chars): Note dans la liste")
    assert {"PERSON", "VOICE", "DELEGATE", "PA ANSWER", "PROGRESS", "SPEECH", "BARGE-IN", "TRUNCATION"} <= {row["lane"] for row in result["transcript"]}
    assert result["person_words_source"] == "request_boundary+exchange"


def test_pa_answer_text_comes_from_the_trace_or_from_the_symphonia_run(result):
    answers = {row["delegation"]: row["text"] for row in result["transcript"] if row["lane"] == "PA ANSWER"}
    assert "C'est lancé : je crée la carte." in answers["item_1"] and "model claude-sonnet-5-5, effort rapid" in answers["item_1"]
    assert "Le projet Alpha avance" in answers["item_2"]


def test_exchange_timing_is_exact_with_the_s9_fields_and_anchored_on_the_delegation_without_them(tmp_path):
    events = list(review_module.bench.read_events(write_trace(tmp_path / "t.jsonl", scenario())))
    timings = review_module.exchange_timings(events)
    by_ids = {tuple(e["data"].get("delegation_ids") or []): timings[id(e)] for e in events if e["kind"] == "voice.live.exchange" and e["data"].get("delegation_ids")}
    exact, anchored = by_ids[("item_2",)], by_ids[("item_1",)]
    assert exact["source"] == "exact" and (exact["end"] - exact["start"]).total_seconds() == 1.5
    # item_1: journaled 5 s after its delegation was offered; the person's speech ends AT the delegation, not at the close
    assert anchored["source"] == "anchored on delegation" and anchored["user_end"] == T0 + timedelta(seconds=21)


def test_user_turn_events_replace_the_rebuilt_words(tmp_path):
    rows = [ev(0, "launcher.start"),
            ev(5, "voice.live.user_turn", session_id=SESSION, turn_index=1, text="Alors je voulais dire", chars=21, fragments=4, speech_ms=2000,
               flush_reason="person_resumed", model_audio_age_ms_at_start=None, since_previous_turn_ms=None),
            ev(8, "voice.live.user_turn", session_id=SESSION, turn_index=2, text="que le panneau reste fermé.", chars=27, fragments=5, speech_ms=2500,
               flush_reason="delegation", model_audio_age_ms_at_start=300, since_previous_turn_ms=3000)]
    events = list(review_module.bench.read_events(write_trace(tmp_path / "t.jsonl", rows)))
    timings = review_module.exchange_timings(events)
    utterances, source = review_module.person_utterances(events, timings)
    assert source == "user_turn" and len(utterances) == 1
    assert utterances[0]["text"] == "Alors je voulais dire que le panneau reste fermé." and utterances[0]["n"] == 2
    assert utterances[0]["model_audio_age_ms"] == 300


# ----------------------------------------------------------------------------- PA turns


def test_pa_turn_is_joined_with_the_symphonia_run_by_turn_id(result):
    first = next(d for d in result["delegations"] if d["delegation_id"] == "item_1")
    run = first["run"]
    assert run["model"] == "claude-sonnet-5-5" and run["model_key"] == "opus-5.5-claude"
    assert run["reasoning"]["effective"] == "rapid" and run["reasoning"]["provider_value"] == "low"
    assert [p["step"] for p in run["passes"]] == [1, 2] and run["passes"][0]["prepare_ms"] == 1200.0 and run["sum_prepare_ms"] == 2100.0
    assert run["tool_calls"][0]["tool"] == "delegated_mission.create" and run["tool_calls"][0]["approx_ms"] == 3000
    assert run["invalid_output_retries"] == [{"step": 1, "reason_code": "no_fence"}] and run["total_s"] == 23.0 and run["status"] == "completed"
    second = next(d for d in result["delegations"] if d["delegation_id"] == "item_2")
    assert second["run"] is None  # no journal for that turn: said by D10


# ----------------------------------------------------------------------------- detectors


def test_d1_answers_never_said_with_the_reason(result):
    items = anomaly(result, "D1")["items"]
    assert any("item_1" in i["text"] and "never said" in i["text"] and "held_for_brain_timeout" in i["text"] for i in items)
    assert any("item_3" in i["text"] and "interrupted after 0 ms" in i["text"] for i in items)
    assert not any("item_2" in i["text"] for i in items)


def test_d2_long_dictation_answered_by_hum_is_a_lost_request(result):
    items = anomaly(result, "D2")["items"]
    assert len(items) == 1 and "menu se replie" in items[0]["said"]


def test_d3_word_by_word_replies_are_a_choppy_cluster(result):
    (item,) = anomaly(result, "D3")["items"]
    assert "4 short person fragments" in item["text"] and item["voice"][0] == "Juste"


def test_d4_lifecycle_flips_inside_the_conversation(result):
    texts = [i["text"] for i in anomaly(result, "D4")["items"]]
    assert any(t.startswith("active -> sleep") for t in texts) and any(t.startswith("sleep -> active") for t in texts)
    assert not any(t.startswith("starting -> active") for t in texts)


def test_d5_long_silences_and_unanswered_turns(result):
    texts = [i["text"] for i in anomaly(result, "D5")["items"]]
    assert any("5.2 s from the end of the person's turn" in t for t in texts)
    assert any("no output" in t and "person_resumed" in t for t in texts)


def test_d6_orb_thinking_while_only_the_pa_works(result):
    assert any("orb thinking for" in i["text"] for i in anomaly(result, "D6")["items"])


def test_d7_contentless_replies(result):
    assert any("only 'Hum.'" in i["text"] for i in anomaly(result, "D7")["items"])


def test_d8_truncations_carry_their_speech(result):
    (item,) = anomaly(result, "D8")["items"]
    assert "742 bytes" in item["text"] and item["speech_id"] == "sp-item_2"


def test_d9_warnings_are_grouped_by_kind(result):
    texts = " ".join(i["text"] for i in anomaly(result, "D9")["items"])
    assert "core.brain.turn_slow x1" in texts and "voice.speech.abandoned x1" in texts


def test_d10_missing_run_journal_and_pre_s9_logs_are_said(result):
    texts = " ".join(i["text"] for i in anomaly(result, "D10")["items"])
    assert "no Symphonia run journal" in texts and "no `voice.live.user_turn`" in texts
    assert "voice.live.session_config" not in texts  # the fixture has one


def test_d11_pa_turn_waste(result):
    texts = " ".join(i["text"] for i in anomaly(result, "D11")["items"])
    assert "PA turn took" in texts and "no_fence" in texts and "paid twice" in texts


def test_d12_speech_cut_before_it_was_heard(result):
    assert len(anomaly(result, "D12")["items"]) == 1


def test_d13_request_shorter_than_the_speech(result):
    (item,) = anomaly(result, "D13")["items"]
    assert "request carried 40 chars" in item["text"] and "bouton de partage" in item["said_tail"]


def test_d14_delegated_acknowledgement(result):
    assert any("delegated an acknowledgement" in i["text"] for i in anomaly(result, "D14")["items"])


def test_d16_safety_nets_that_forced_a_delegation(result):
    texts = " ".join(i["text"] for i in anomaly(result, "D16")["items"])
    assert "promise guard" in texts


# ----------------------------------------------------------------------------- scorecard, output


def test_scorecard_verdicts(result):
    verdicts = {row["criterion"]: row["verdict"] for row in result["scorecard"]}
    assert verdicts["Chit-chat first word"] == "FAIL"
    assert verdicts["Lost answers"] == "FAIL"
    assert verdicts["Real session of at least 10 exchanges"] == "FAIL"  # 8 exchanges with person speech
    assert verdicts["Request -> first content p50"] in {"PASS", "FAIL"}


def test_markdown_and_json_render_every_section(result):
    text = review_module.render_markdown(result)
    for heading in ("## 1. Scorecard", "## 2. Anomalies", "## 3. Conversation transcript", "## 4. Orb and voice state timeline", "## 5. PA turns"):
        assert heading in text
    assert DICTATION in text, "the whole dictation is printed, not cut"
    data = json.loads(review_module.to_json(result))
    assert data["scorecard"] and data["anomalies"] and data["delegations"][0]["run"]["model"] == "claude-sonnet-5-5"


def test_cli_writes_the_review_and_survives_a_missing_symphonia(tmp_path, capsys):
    trace = write_trace(tmp_path / "trace.jsonl", scenario())
    out = tmp_path / "out" / "review.md"
    assert review_module.main(["--trace", str(trace), "--no-symphonia", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "# Maestro session review" in text and "not available" in text
    assert review_module.main(["--trace", str(tmp_path / "missing.jsonl")]) == 2


def test_server_log_warnings_of_the_window_are_listed(result):
    assert result["server_log"]["total"] == 1 and result["server_log"]["groups"][0]["message"] == "slow thing"


# ----------------------------------------------------------------------------- S12: the voice only converses


def converse_events(*extra: dict) -> list[dict]:
    rows = [ev(0, "launcher.start"),
            ev(3, "voice.live.session_config", session_id=SESSION, model="gpt-live-1.1", voice="cedar", turn_detection="provider_managed",
               instructions_chars=5600, delegation="none", assistant_mode=True),
            ev(10, "voice.live.user_turn", session_id=SESSION, turn_index=1, text="Crée un dossier Factures dans le projet Alpha.", chars=45,
               fragments=7, speech_ms=2500, flush_reason="voice_answered", model_audio_age_ms_at_start=None, since_previous_turn_ms=None),
            ev(11.3, "voice.live.utterance_sent", session_id=SESSION, utterance_id=f"live:{SESSION}:1", chars=45, end_reason="quiet", quiet_ms=1210,
               attempts=1, outcome="accepted", send_ms=40, cut_to_accepted_ms=45, text="Crée un dossier Factures dans le projet Alpha."),
            ev(30, "voice.live.user_turn", session_id=SESSION, turn_index=2, text="Et note aussi que la facture 42 manque.", chars=40,
               fragments=7, speech_ms=2500, flush_reason="quiet", model_audio_age_ms_at_start=None, since_previous_turn_ms=20000)]
    return [*rows, *extra]


def converse_result(tmp_path, *extra: dict) -> dict:
    events = list(review_module.bench.read_events(write_trace(tmp_path / "trace.jsonl", converse_events(*extra))))
    begin, end = review_module.bench.launch_window(events, -1)
    window = [e for e in events if e["_t"] >= begin]
    return review_module.review(window, window="test", window_end=window[-1]["_t"], symphonia=None, begin=begin)


def test_a_voice_that_does_not_delegate_retires_the_delegation_detectors(tmp_path):
    result = converse_result(tmp_path)
    ids = {a["id"] for a in result["anomalies"]}
    assert {"D17", "D18"} <= ids
    assert not ids & {"D1", "D2", "D13", "D14", "D16"}, "the delegation world is not judged on a session without delegation"
    assert any(row["lane"] == "UTTERANCE" and "45 chars" in row["text"] for row in result["transcript"])


def test_d17_a_person_turn_never_handed_to_the_brains_is_flagged(tmp_path):
    result = converse_result(tmp_path)
    (item,) = anomaly(result, "D17")["items"]
    assert "40 chars said, no `voice.live.utterance_sent`" in item["text"] and "facture 42" in item["said"]


def test_d17_failed_and_slow_hand_overs_are_flagged(tmp_path):
    failed = ev(31.5, "voice.live.utterance_failed", level="error", session_id=SESSION, utterance_id=f"live:{SESSION}:2", chars=40, end_reason="quiet",
                attempts=7, exception_type="ClientConnectorError", http_status=None, code=None, retryable=True, send_ms=20000)
    slow = ev(11.4, "voice.live.utterance_sent", session_id=SESSION, utterance_id=f"live:{SESSION}:9", chars=5, end_reason="quiet", quiet_ms=1200,
              attempts=3, outcome="accepted", send_ms=4000, cut_to_accepted_ms=4100, text="Merci.")
    texts = " ".join(i["text"] for i in anomaly(converse_result(tmp_path, failed, slow), "D17")["items"])
    assert "NOT handed to Core after 7 attempt(s)" in texts and "handed over slowly (4100 ms" in texts


def test_d17_a_turn_lost_by_the_core_outbox_is_flagged_loudly(tmp_path):
    lost = ev(40, "core.brain.symphonia.utterance.dropped", level="error", utterance_id=f"live:{SESSION}:3", reason="too_old", chars=900, attempt=12)
    refused = ev(41, "core.brain.symphonia.utterance.refused", level="error", utterance_id=f"live:{SESSION}:4", code="maestro_session_closed", status=409, chars=12)
    texts = " ".join(i["text"] for i in anomaly(converse_result(tmp_path, lost, refused), "D17")["items"])
    assert "LOST by Core's outbox (dropped: too_old, 900 chars" in texts and "refused: maestro_session_closed" in texts


def test_d18_a_speak_publication_never_said_is_flagged_and_a_said_one_is_not(tmp_path):
    queued = lambda t, ann: ev(t, "core.brain.symphonia.speech.received", announcement_id=ann, candidate_id="c", mode="spoken", verbatim=False,
                               supersedes=[], outcome="queued", delivery="speak", withdrawn=[])
    said = ev(21, "voice.speech.started", kind="result", work_id="speech_publication:speak:mann_said", speech_id="s1")
    result = converse_result(tmp_path, queued(20, "mann_said"), said, queued(22, "mann_lost"), ev(400, "voice.lifecycle.state", state="active", code=None))
    (item,) = anomaly(result, "D18")["items"]
    assert "mann_lost" in item["text"] and "never said" in item["text"]



# ----------------------------------------------------------------------------- S13: the voice never cuts the person


def _sent(seconds: float, number: int, *, reason: str, quiet_ms: int, text: str = "mot") -> dict:
    return ev(seconds, "voice.live.utterance_sent", session_id=SESSION, utterance_id=f"live:{SESSION}:{number}", chars=len(text), end_reason=reason,
              quiet_ms=quiet_ms, attempts=1, outcome="accepted", send_ms=2, cut_to_accepted_ms=2, text=text)


def test_d19_flags_the_voice_answering_a_pause_of_the_person_with_the_real_quiet_ms_of_2026_12_17(tmp_path):
    """09:22:02-09:22:38 : « une / lecture / de l'activité », « Vous / avez raison » : 12 tours coupés par `voice_answered` à 301-399 ms."""
    real = [389, 392, 360, 368, 399, 301, 380, 375, 371, 367, 716, 764]
    rows = [_sent(40 + index, 10 + index, reason="voice_answered", quiet_ms=ms, text="rien en") for index, ms in enumerate(real)]
    rows.append(_sent(70, 40, reason="quiet", quiet_ms=1205))  # a real end of turn is not talking over
    rows.append(_sent(72, 41, reason="voice_answered", quiet_ms=950))  # answering after FLOOR_HOLD_S is not either
    result = converse_result(tmp_path, *rows)
    assert anomaly(result, "D19")["count"] == 12
    row = next(r for r in result["scorecard"] if r["criterion"] == "Voice never talks over the person")
    assert row["verdict"] == "FAIL" and row["measured"] == "12"


def test_d19_is_clean_when_the_floor_guard_held_every_pause(tmp_path):
    rows = [_sent(40, 10, reason="quiet", quiet_ms=1210),
            ev(41, "voice.live.floor_held", phase="start", output_id="o1", gap_ms=350, session_id=SESSION)]
    result = converse_result(tmp_path, *rows)
    assert anomaly(result, "D19")["count"] == 0
    assert "1 prevented" in anomaly(result, "D19")["hint"]
    assert next(r for r in result["scorecard"] if r["criterion"] == "Voice never talks over the person")["verdict"] == "PASS"


def test_d20_flags_a_progress_point_said_by_the_voice(tmp_path):
    progress = ev(50, "voice.speech.started", kind="progress", work_id="speech_progress:pub:mann_" + "1" * 32, speech_id="p1")
    result = converse_result(tmp_path, progress)
    assert anomaly(result, "D20")["count"] == 1
    assert next(r for r in result["scorecard"] if r["criterion"] == "Progress never said")["verdict"] == "FAIL"


def test_request_to_first_content_is_measured_from_the_end_of_the_utterance_to_the_first_speak_said():
    queued = lambda t, n: ev(t, "core.brain.symphonia.utterance.queued", utterance_id=f"live:{SESSION}:{n}", chars=10, end_reason="quiet", pending=1)
    said = lambda t, ann: ev(t, "voice.speech.started", kind="result", work_id=f"speech_publication:speak:{ann}", speech_id="s")
    events = [queued(10, 1), queued(14, 2), said(40, "mann_a"), queued(100, 3), said(112, "mann_b"),
              ev(120, "voice.speech.started", kind="progress", work_id="speech_progress:pub:mann_x", speech_id="p")]
    for index, row in enumerate(events):
        row["_t"] = datetime.fromisoformat(row["ts"])
    stats = review_module.request_to_first_content(events)
    assert stats["n"] == 2 and stats["p50"] == pytest.approx(21.0) and stats["max"] == pytest.approx(30.0)


def test_utterance_lane_turns_are_joined_to_their_utterances_by_time_and_id(tmp_path):
    runs = tmp_path / "agent-runs"
    run_dir = runs / ("assistant-" + "c" * 32)
    run_dir.mkdir(parents=True)
    started = T0 + timedelta(seconds=12)
    rows = [{"event": "run_start", "agent_id": "alfred-core", "at": started.isoformat(), "instance": {"reason_kind": "conversation_turn"}},
            {"event": "model_call", "at": (started + timedelta(seconds=3)).isoformat()},
            {"event": "run_end", "status": "completed", "steps": 1, "at": (started + timedelta(seconds=20)).isoformat()}]
    (run_dir / "events.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    other = runs / ("assistant-" + "d" * 32)
    other.mkdir()
    (other / "events.jsonl").write_text(json.dumps({"event": "run_start", "agent_id": "x", "at": started.isoformat(),
                                                    "instance": {"reason_kind": "workflow"}}), encoding="utf-8")
    events = [ev(11.0, "core.brain.symphonia.utterance.queued", utterance_id=f"live:{SESSION}:1", chars=45, end_reason="quiet", pending=1),
              ev(11.4, "core.brain.symphonia.utterance.sent", utterance_id=f"live:{SESSION}:1", task="started", speech="woken", chars=45),
              ev(15.0, "core.brain.symphonia.utterance.queued", utterance_id=f"live:{SESSION}:2", chars=9, end_reason="quiet", pending=1),
              ev(16.0, "core.brain.symphonia.utterance.sent", utterance_id=f"live:{SESSION}:2", task="grouped", speech="woken", chars=9)]
    for row in events:
        row["_t"] = datetime.fromisoformat(row["ts"])
    found = review_module.list_utterance_runs(runs, T0, T0 + timedelta(minutes=5))
    assert [r["turn_id"] for r in found] == ["c" * 32], "only Home conversation_turn runs belong to the utterance lane"
    (turn,) = review_module.join_utterance_lane(events, found)
    assert turn["utterance_ids"] == [f"live:{SESSION}:1", f"live:{SESSION}:2"]
    assert turn["cut_to_run_s"] == pytest.approx(1.0) and turn["passes"] == 0 and turn["status"] == "completed"
    assert turn["summary"]["model_calls"] == 1


def test_d21_flags_a_reply_generated_but_never_heard(tmp_path):
    muted = ev(50, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text="T'es là ?",
               model_text="Oui, je suis là.", user_chars=8, model_chars=16, heard_chars=0, heard=False, commentary_appends=0)
    played = ev(60, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text="Merci",
                model_text="Avec plaisir, bonne journée.", user_chars=5, model_chars=28, heard_chars=28, heard=True, commentary_appends=0)
    old = ev(70, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text="Salut",
             model_text="Bonjour à vous.", user_chars=5, model_chars=15, commentary_appends=0)  # trace d'avant S16 : pas de champ
    result = converse_result(tmp_path, muted, played, old)
    (item,) = anomaly(result, "D21")["items"]
    assert "never played" in item["text"] and "Oui, je suis là." in item["said"]


def test_d22_flags_a_bare_filler_with_no_answer_after_it_and_not_one_that_was_followed(tmp_path):
    def reflex(at_s, user, model):
        return ev(at_s, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text=user, model_text=model,
                  user_chars=len(user), model_chars=len(model), heard_chars=len(model), heard=True, commentary_appends=0)

    rows = [reflex(50, "Explique-moi d'où ça vient", "J'y pense."),               # filler, nothing follows
            reflex(100, "Affiche-moi le board", "Je regarde."),                       # filler, but an answer is said 8 s later
            ev(108, "voice.speech.started", kind="result", work_id="speech_publication:speak:mann_" + "a" * 32, speech_id="s1"),
            reflex(200, "Dis-moi tout", "Voici ce que je sais : le projet Vatinel est actif, rien n'attend de vous."),  # substantive
            reflex(300, "", "Maestro ?")]                                                # a fragment without a person turn
    result = converse_result(tmp_path, *rows)
    (item,) = anomaly(result, "D22")["items"]
    assert "J'y pense." in item["text"] and "Explique-moi" in item["user"]


def test_d23_flags_the_same_topic_said_twice_in_a_session_and_not_two_different_ones(tmp_path):
    def said(at_s, text):
        return ev(at_s, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text="ok",
                  model_text=text, user_chars=2, model_chars=len(text), heard_chars=len(text), heard=True, commentary_appends=0)

    rows = [said(50, "Le mot Jarvis ne figure que sur la carte Suivi des coûts, il vient d'un ancien compte rendu."),
            said(90, "Le mot Jarvis ne figure que sur la carte Suivi des coûts, il vient d'un ancien compte rendu du onze."),
            said(130, "Votre rendez-vous de demain est confirmé à neuf heures avec l'équipe de Vatinel.")]
    (item,) = anomaly(converse_result(tmp_path, *rows), "D23")["items"]
    assert "repeats what was said" in item["text"] and "Jarvis" in item["said"]


def test_d24_flags_earlier_sessions_replayed_in_the_initial_context_and_a_rebrief_flood(tmp_path):
    served = ev(5, "voice.initial_context.served", session_id=SESSION, hash="abc",
                messages=[{"role": "developer", "text": "Contexte d'ouverture"}, {"role": "user", "text": "Parle-moi de la branche Jarvis"},
                          {"role": "assistant", "text": "La branche Jarvis ..."}])
    clean = ev(6, "voice.initial_context.served", session_id=SESSION, hash="def", messages=[{"role": "developer", "text": "Contexte d'ouverture"}])
    flood = ev(4, "core.brain.symphonia.speech.relayed", delivery="quiet", chars=7000)
    config = ev(5.5, "voice.live.session_config", session_id=SESSION, model="gpt-live-1.1", voice="cedar", turn_detection="provider_managed",
                instructions_chars=5600, delegation="none", assistant_mode=True)
    items = anomaly(converse_result(tmp_path, served, clean, flood, config), "D24")["items"]
    texts = " ".join(i["text"] for i in items)
    assert "2 heard turn(s)" in texts and "7000 chars of silent re-brief" in texts and len(items) == 3  # le scénario de base ouvre aussi une séance à 3 s


def test_d25_flags_voice_outputs_reported_only_at_session_close(tmp_path):
    stop = ev(100, "live.lifecycle.stopped", session_id=SESSION, state="stopped")
    late = ev(101, "core.brain.symphonia.observation.posted", count=4, kinds=["voice_output"], accepted=4)
    early = ev(60, "core.brain.symphonia.observation.posted", count=1, kinds=["voice_output"], accepted=1)
    (item,) = anomaly(converse_result(tmp_path, stop, late, early), "D25")["items"]
    assert "4 voice outputs reported to Speech only at session close" in item["text"]


def test_audit_memory_lists_the_stores_with_their_oldest_item(tmp_path):
    import sqlite3

    root = tmp_path / "symphonia"
    (root / ".symphonia").mkdir(parents=True)
    con = sqlite3.connect(root / ".symphonia" / "displayer_runtime.sqlite")
    con.execute("create table maestro_speech_state (id text, current_topic text, topic_updated_at text)")
    con.execute("insert into maestro_speech_state values ('s', 'Accès au dossier Jarvis', '2026-12-11T14:47:24Z')")
    con.execute("create table maestro_speech_items (id text, body text, updated_at text)")
    con.executemany("insert into maestro_speech_items values (?,?,?)", [("a", "x" * 100, "2026-12-12T08:00:00Z"), ("b", "y", "2026-12-17T17:00:00Z")])
    con.commit()
    con.close()
    served = ev(5, "voice.initial_context.served", session_id=SESSION, hash="abc", messages=[{"role": "developer", "text": "Contexte"}])
    served["_t"] = datetime.fromisoformat(served["ts"])
    text = review_module.audit_memory(root, [served], now=datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc))
    assert "`maestro_speech_state` | 1 |" in text and "2026-12-11T14:47:24" in text
    assert "`maestro_speech_items` | 2 |" in text and "2026-12-12T08:00:00" in text
    assert "| developer |" in text and "| abc |" in text


def test_d22_s16e_a_filler_followed_by_a_relayed_answer_within_30_seconds_is_not_flagged(tmp_path):
    def reflex(at_s, user, model):
        return ev(at_s, "voice.live.exchange", session_id=SESSION, kind="reflex", close_reason="user_spoke_again", user_text=user, model_text=model,
                  user_chars=len(user), model_chars=len(model), heard_chars=len(model), heard=True, commentary_appends=0)

    rows = [reflex(50, "Qu'est-ce qu'il y a dans la réunion ?", "Je regarde ça pour vous."),          # 24 chars, answer 25 s later: fine
            ev(75, "voice.speech.started", kind="result", work_id="speech_publication:speak:mann_" + "a" * 32, speech_id="s1"),
            reflex(200, "Explique-moi", "Je regarde ça pour vous.")]                                    # no answer: a dead end
    (item,) = anomaly(converse_result(tmp_path, *rows), "D22")["items"]
    assert "Explique-moi" in item["user"]
