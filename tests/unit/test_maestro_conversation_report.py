"""Banc de latence Maestro (`scripts/maestro_conversation_report.py`) sur une petite trace aux formes réelles."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "maestro_conversation_report.py"
_spec = importlib.util.spec_from_file_location("maestro_conversation_report", SCRIPT)
report_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report_module)

T0 = datetime(2026, 12, 14, 18, 0, 0, tzinfo=timezone.utc)
CONVERSATION = "conv-1"


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


def ev(seconds: float, event_kind: str, /, **data) -> dict:
    return {"ts": at(seconds), "kind": event_kind, "level": "info", "message": "", "data": data}


def correlation(item: str) -> str:
    return f"live:{CONVERSATION}:{item}"


def delegation(start: float, item: str, session: str, *, user_text: str, ack: str, pa_turn: float, spoken_after: float | None, heard: str | None = None):
    """Une demande déléguée complète : offerte, soumise, PA, (réponse dite), échange délégué."""

    cid = correlation(item)
    rows = []
    if heard:
        rows.append(ev(start - 0.5, "voice.live.request_boundary", session_id=session, text=heard, decision="kept_after_gap"))
    rows += [
        ev(start, "voice.live.delegation", status="offered", session_id=session, correlation_id=cid, delegation_id=item),
        ev(start + 0.3, "voice.live.delegation", status="first_audio", session_id=session, correlation_id=cid, first_audio_ms=300),
        ev(start + 0.5, "voice.live.delegation", status="brain_turn_submitted", session_id=session, correlation_id=cid, submit_ms=500),
        ev(start + 1.0, "core.brain.symphonia.turn_dispatched", correlation_id=cid),
        ev(start + 1.7, "core.brain.symphonia.ack.reflex_said", correlation_id=cid, index=0),
        ev(start + 2.0, "voice.live.exchange", session_id=session, kind="delegated", delegated=True, delegation_ids=[item], user_text=user_text, model_text=ack, response_ms=500, first_audio_ms=600),
        ev(start + 1.0 + pa_turn, "core.brain.symphonia.turn_completed", correlation_id=cid),
        ev(start + 1.0 + pa_turn, "core.brain.latency.work_completed", correlation_id=cid, elapsed_ms=(pa_turn + 0.5) * 1000),
    ]
    if spoken_after is not None:
        rows.append(ev(start + 1.0 + pa_turn + spoken_after, "voice.speech.started", correlation_id=cid, kind="result", work_id="speech_publication:speak:x"))
    return rows


def build_trace() -> list[dict]:
    rows = [ev(0, "launcher.start")]
    # Demande 1 : réponse dite 10 s après la fin du PA (PA 30 s) ; une relance creuse pendant l'attente.
    rows += delegation(10, "item_a", "s1", user_text="Résume mes cartes ouvertes", ack="Je regarde.", pa_turn=30, spoken_after=10)
    rows.append(ev(25, "voice.live.exchange", session_id="s1", kind="relayed", delegated=False, user_text="", model_text="J'y travaille.", close_reason="commentary"))
    # Demande 2 : acquiescement délégué (« Ouais »), PA 12 s, dit 14 s après.
    rows += delegation(100, "item_b", "s1", user_text="Allô", ack="Un instant.", pa_turn=12, spoken_after=14, heard="Ouais")
    # Demande 3 : séance fermée avant la réponse -> perdue.
    rows += delegation(200, "item_c", "s2", user_text="Cherche la carte Bug", ack="Entendu.", pa_turn=40, spoken_after=None)
    rows.append(ev(220, "live.lifecycle.stopped", session_id="s2"))
    # Échanges de bavardage sans délégation.
    rows.append(ev(300, "voice.live.exchange", session_id="s1", kind="relayed", delegated=False, user_text="Tu vas bien ?", model_text="Très bien, merci.", response_ms=400, first_audio_ms=520))
    # Fin de parole -> premier audio (Slice 04) : deux bavardages (0,9 s, 2,1 s) et une demande déléguée (ignorée du bavardage).
    rows.append(ev(301, "voice.live.turn_first_audio", session_id="s1", kind="chit_chat", delegated=False, speech_end_to_first_audio_ms=900))
    rows.append(ev(310, "voice.live.turn_first_audio", session_id="s1", kind="chit_chat", delegated=False, speech_end_to_first_audio_ms=2100))
    rows.append(ev(311, "voice.live.turn_first_audio", session_id="s1", kind="delegated", delegated=True, speech_end_to_first_audio_ms=600))
    rows.append(ev(5000, "voice.output_started"))
    rows.sort(key=lambda row: row["ts"])
    return rows


def write_trace(path: Path, rows: list[dict]) -> Path:
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    lines.insert(3, "")  # ligne vide
    lines.insert(5, "{pas du json")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def report_for(tmp_path: Path) -> dict:
    trace = write_trace(tmp_path / "trace.jsonl", build_trace())
    events = list(report_module.read_events(trace))
    return report_module.build_report(events)


def test_request_timings_and_lost_answers(tmp_path):
    report = report_for(tmp_path)
    first, second, third = report["requests"]
    assert first["user_text"] == "Résume mes cartes ouvertes"
    assert first["pa_turn_s"] == 30.0
    assert first["pa_work_s"] == 30.5
    assert first["pa_done_to_spoken_s"] == 10.0
    assert first["request_to_answer_s"] == 41.0  # 1 s de transmission + 30 s de PA + 10 s avant la parole
    assert first["first_content_s"] == first["request_to_answer_s"]
    assert first["ack_first_audio_s"] == 0.3
    assert not first["answer_lost"]
    assert second["request_to_answer_s"] == 27.0
    assert third["answer_lost"] and third["request_to_answer_s"] is None
    assert third["session_closed_before_answer"]
    summary = report["summary"]
    assert summary["requests"] == 3 and summary["answers_lost"] == 1
    assert summary["request_to_answer_s"]["n"] == 2
    assert summary["request_to_answer_s"]["p50"] == 34.0
    assert summary["pa_turn_s"]["max"] == 40.0


def test_empty_acks_backchannels_and_acknowledgements(tmp_path):
    report = report_for(tmp_path)
    first, second, third = report["requests"]
    assert first["empty_ack_detail"] == {"voice_ack": 1, "reflex_said": 1, "ack_speech_started": 0, "backchannels": 1}
    assert first["backchannel_texts"] == ["J'y travaille."]
    assert first["empty_acks"] == 2
    assert not first["acknowledgement_delegated"]
    assert second["acknowledgement_delegated"]
    summary = report["summary"]
    assert summary["acknowledgements_delegated"] == 1
    assert summary["delegated_backchannels"] == 1
    assert summary["empty_acks_total"] == 4
    assert summary["requests_with_more_than_one_empty_ack"] == 1


def test_exchange_rows_cover_the_person_to_voice_latency(tmp_path):
    report = report_for(tmp_path)
    chat = [row for row in report["exchanges"] if row["user_text"] == "Tu vas bien ?"]
    assert chat and chat[0]["first_audio_s"] == 0.52 and not chat[0]["delegated"]
    assert report["summary"]["speech_end_to_first_audio_s"]["n"] == 4
    delegated = report["summary"]["delegated_speech_end_to_first_audio_s"]
    assert delegated["n"] == 3 and delegated["p50"] == 0.6


def test_chit_chat_first_audio_is_measured_from_the_end_of_the_turn_event(tmp_path):
    summary = report_for(tmp_path)["summary"]
    chat = summary["chit_chat_speech_end_to_first_audio_s"]
    assert chat["n"] == 2 and chat["max"] == 2.1  # la demande déléguée n'est pas du bavardage
    assert summary["chit_chat_over_target"] == 1  # 2,1 s >= 1,5 s ; 0,9 s est dans la cible
    rendered = report_module.render_markdown(report_for(tmp_path), "fenêtre")
    assert "Bavardage : fin de parole -> premier audio" in rendered and "au-dessus de la cible" in rendered


def test_acknowledgement_detector():
    is_ack = report_module.is_acknowledgement
    assert is_ack("Ouais") and is_ack("Allô") and is_ack("Mm.") and is_ack("ok, d'accord")
    assert not is_ack("Ouais, vas-y, je vais faire un petit tour de test")
    assert not is_ack("") and not is_ack("Cherche la carte Bug")


def test_cli_filters_by_time_range_and_launch_and_renders(tmp_path, capsys):
    trace = write_trace(tmp_path / "trace.jsonl", build_trace())
    assert report_module.main(["--trace", str(trace), "--json", "--since", "2026-12-14T18:01:00Z", "--until", "2026-12-14T18:06:00Z"]) == 0
    windowed = json.loads(capsys.readouterr().out)
    assert [request["user_text"] for request in windowed["requests"]] == ["Allô", "Cherche la carte Bug"]
    assert report_module.main(["--trace", str(trace)]) == 0  # dernier lancement
    markdown = capsys.readouterr().out
    assert "## Demandes déléguées" in markdown and "perdue (séance fermée)" in markdown and "| Demande -> début de la réponse | 2 |" in markdown
    assert report_module.main(["--trace", str(tmp_path / "absent.jsonl")]) == 2


def test_percentile_interpolates():
    assert report_module.percentile([1, 2, 3, 4], 0.5) == 2.5
    assert report_module.percentile([10], 0.95) == 10
    assert report_module.percentile([], 0.5) is None


def test_a_short_real_progress_point_is_never_counted_as_an_empty_ack(tmp_path):
    """Slice 06 (F5) : un point d'étape réel est court mais a du contenu ; seul son genre (`progress_appends`) le dit."""

    rows = build_trace()
    first = correlation("item_a")
    rows.append(ev(22, "core.brain.symphonia.progress.said", correlation_id=first, seq=7, n=1, chars=24))
    rows.append(ev(22.5, "voice.live.exchange", session_id="s1", kind="relayed", delegated=False, user_text="",
                   model_text="Je lis votre agenda.", close_reason="commentary", commentary_appends=1, progress_appends=1))
    rows.sort(key=lambda row: row["ts"])
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    report = report_module.build_report(list(report_module.read_events(path)))
    first_request = report["requests"][0]
    assert first_request["backchannel_texts"] == ["J'y travaille."], "only the contentless one is a backchannel"
    assert first_request["empty_acks"] == 2 and first_request["progress_updates"] == 1
    assert report["summary"]["progress_updates_total"] == 1 and report["summary"]["delegated_backchannels"] == 1
    assert "Points d'étape réels" in report_module.render_markdown(report, "fenêtre")
