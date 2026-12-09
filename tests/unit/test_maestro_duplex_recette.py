"""La recette fournisseur réel (`scripts/maestro_duplex_recette.py`) sans réseau : plan et opt-in, lecture du fil,
rapport sans clé, voix de démonstration jamais recréée (Slice 05 de maestro-duplex-live11-custom-voices)."""

from __future__ import annotations

import json

import pytest

from jarvis.runtime import voice_profiles as vp
from scripts import maestro_duplex_recette as recette

KEY = "sk-proj-" + "A1b2C3d4" * 6


def test_without_steps_nothing_is_planned_and_nothing_reaches_the_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(recette, "read_key", lambda path: (KEY, "env OPENAI_API_KEY"))

    async def forbidden(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("aucune étape réseau sans --steps")

    for name in ("step_session", "step_delegation", "step_custom_session", "step_preview", "step_unknown_voice",
                 "create_voice"):
        monkeypatch.setattr(recette, name, forbidden)
    assert recette.main(["--out", str(tmp_path / "out")]) == 0
    printed = capsys.readouterr().out
    assert "rien n'est lancé ni facturé" in printed and KEY not in printed
    assert not (tmp_path / "out").exists()


def test_the_plan_needs_a_key_and_a_custom_voice_and_creates_only_on_its_own_flag():
    steps = recette.parse_steps("all")
    assert steps == list(recette.STEPS)
    no_key = recette.plan(steps, key_present=False, create_voice=True, voice_id=None, inventory_voice=None)
    assert all(not row["run"] and row["reason"] == "no_key" for row in no_key)
    plain = recette.plan(steps, key_present=True, create_voice=False, voice_id=None, inventory_voice=None)
    assert [row["step"] for row in plain] == list(recette.STEPS)  # pas de création sans --create-voice
    custom = next(row for row in plain if row["step"] == "custom-session")
    assert not custom["run"] and custom["reason"].startswith("no_custom_voice")
    assert all(row["run"] for row in plain if row["step"] != "custom-session")
    created = recette.plan(["custom-session"], key_present=True, create_voice=True, voice_id=None, inventory_voice=None)
    assert [(row["step"], row["run"]) for row in created] == [("create-voice", True), ("custom-session", True)]
    reused = recette.plan([], key_present=True, create_voice=True, voice_id=None, inventory_voice="voice_abc")
    assert reused == [{"step": "create-voice", "run": True, "reason": None, "reuses": "voice_abc"}]


def test_steps_are_parsed_strictly():
    assert recette.parse_steps(None) == [] and recette.parse_steps("") == []
    assert recette.parse_steps("session, preview,session") == ["session", "preview"]
    with pytest.raises(SystemExit):
        recette.parse_steps("session,clone")


def test_the_key_never_reaches_a_report(tmp_path):
    report = {"started_at": "t", "model": "gpt-live-1.1", "transport": "ws", "key_source": "env", "sandbox": "s",
              "steps": [{"step": "session", "status": "error", "reason": None, "wall_s": 1.0,
                         "failures": [f"HTTPStatusError: 401 Bearer {KEY} refused", f"key {KEY}"],
                         "facts": {"headers": {"Authorization": f"Bearer {KEY}"}, "api_key": KEY},
                         "sessions": [], "journal": []}]}
    json_path, md_path = recette.write_report(tmp_path, report, (KEY,))
    for path in (json_path, md_path):
        text = path.read_text(encoding="utf-8")
        assert KEY not in text and "sk-proj" not in text and "[redacted]" in text
    assert json.loads(json_path.read_text(encoding="utf-8"))["steps"][0]["facts"]["api_key"] == "[redacted]"
    assert recette.redact("x sk-otherkey12345 y") == "x [redacted] y"


def test_the_wire_is_summarised_without_audio_or_instructions():
    start = {"type": "session.start", "event_id": "e1", "session": {
        "model": "gpt-live-1.1", "instructions": "Règles…" + vp.performance_note(vp.DEMO_VOICE_DESCRIPTION),
        "delegation": {"type": "client"}, "store": False,
        "audio": {"format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": {"id": "voice_abc"}}}}}
    row = recette.summarize_wire("out", start)
    assert row["voice"] == {"id": "voice_abc"} and row["performance_note"] is True and row["model"] == "gpt-live-1.1"
    assert "instructions" not in row and row["instructions_utf8"] > 0
    audio = recette.summarize_wire("in", {"type": "session.output_audio.delta", "delta": "AAAA" * 100})
    assert audio == {"dir": "in", "type": "session.output_audio.delta", "audio_b64_chars": 400, "voiced": False}
    assert recette.summarize_wire("in", {"type": "session.output_audio.delta",
                                         "delta": "ADA" * 4000})["voiced"] is True
    sent_audio = recette.summarize_wire("out", {"type": "session.input_audio.append", "audio": "AAAA"})
    assert "audio" not in sent_audio and sent_audio["audio_b64_chars"] == 4


def fixture_session() -> list[dict]:
    """Une séance déléguée telle que le fil la montrerait, avec un écho daté du modèle."""

    wire = [
        ("out", {"type": "session.start", "session": {"model": "gpt-live-1.1", "instructions": "r",
                                                      "audio": {"output": {"voice": "marin"}}}}),
        ("in", {"type": "session.started", "session": {"id": "sess_1", "model": "gpt-live-1.1-2026-11-20"}}),
        ("in", {"type": "session.input_transcript.delta", "delta": "Quel est", "start_ms": 1, "end_ms": 2}),
        ("in", {"type": "session.delegation.created", "offset_ms": 900,
                "delegation": {"id": "del_1", "type": "delegation", "target": "client"}}),
        ("out", {"type": "session.commentary.append", "event_id": "a1", "delegation_id": "del_1", "content": "x" * 440}),
        ("out", {"type": "session.commentary.append", "event_id": "a2", "delegation_id": "del_1", "content": "y" * 120}),
        ("in", {"type": "session.commentary.appended", "client_event_id": "a1", "start_ms": 3, "end_ms": 4}),
        ("in", {"type": "session.commentary.appended", "client_event_id": "a2", "start_ms": 5, "end_ms": 6}),
        ("in", {"type": "session.output_audio.delta", "delta": "AAAA"}),
        ("in", {"type": "error", "error": {"code": "invalid_value", "message": "bad"}}),
        ("in", {"type": "session.closed", "reason": "close_requested", "session": {"id": "sess_1"},
                "usage": {"seconds": 12.5}}),
    ]
    return [recette.summarize_wire(direction, message) for direction, message in wire]


def test_the_facts_of_a_session_are_read_from_its_events():
    facts = recette.facts_of(fixture_session())
    assert facts["requested_model"] == "gpt-live-1.1" and facts["echoed_model"] == "gpt-live-1.1-2026-11-20"
    assert facts["started"] and facts["voice_sent"] == "marin" and facts["provider_session_id"] == "sess_1"
    assert facts["delegations"] == ["del_1"] and facts["billed_seconds"] == 12.5
    assert facts["closed_reason"] == "close_requested" and facts["output_audio_b64_chars"] == 4
    assert facts["appends"] == [{"channel": "commentary", "delegation_id": "del_1", "utf8": 440, "acked": True},
                                {"channel": "commentary", "delegation_id": "del_1", "utf8": 120, "acked": True}]
    assert facts["errors"] == [{"code": "invalid_value", "message": "bad"}]
    md = recette.markdown({"started_at": "t", "model": "gpt-live-1.1", "transport": "ws", "key_source": "env",
                           "sandbox": "s", "steps": [{"step": "delegation", "status": "done", "facts": facts,
                                                      "wall_s": 3.2, "failures": []}]})
    assert "## delegation — done" in md and "billed_seconds" in md and "event_types" not in md


def test_the_pa_answer_needs_several_segments():
    assert len(recette.PA_ANSWER.encode("utf-8")) > 450


def test_the_demo_voice_is_found_in_the_sandbox_inventory_and_never_created_twice(tmp_path):
    out = tmp_path / "out"
    assert recette.read_inventory(out) == {} and recette.demo_voice_in({}) is None
    settings: dict = {}
    vp.add_profile(settings, vp.VoiceProfile("voice_demo123", vp.DEMO_VOICE_NAME, vp.DEMO_VOICE_DESCRIPTION, 1))
    path = recette.inventory_path(out)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert recette.demo_voice_in(recette.read_inventory(out)) == "voice_demo123"

    async def no_creation(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("la voix est déjà dans l'inventaire : aucune création")

    import asyncio
    from jarvis.adapters import openai_voices
    result = recette.StepResult("create-voice")
    original = openai_voices.OpenAIVoiceCreator.create
    openai_voices.OpenAIVoiceCreator.create = no_creation
    try:
        assert asyncio.run(recette.create_voice(KEY, out, result)) == "voice_demo123"
    finally:
        openai_voices.OpenAIVoiceCreator.create = original
    assert result.status == "reused" and result.facts == {"voice_id": "voice_demo123"}


def test_the_key_is_read_from_the_environment_first_then_from_the_settings_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert recette.read_key(None) == (KEY, "env OPENAI_API_KEY")
    monkeypatch.delenv("OPENAI_API_KEY")
    settings = tmp_path / "control-center-settings.json"
    settings.write_text(json.dumps({"openai_api_key": KEY}), encoding="utf-8")
    before = settings.stat().st_mtime_ns
    value, source = recette.read_key(settings)
    assert value == KEY and "lecture seule" in source and KEY not in source
    assert settings.stat().st_mtime_ns == before
    assert recette.read_key(tmp_path / "absent.json") == ("", "absent")


def test_a_voice_id_must_look_like_one():
    with pytest.raises(SystemExit):
        recette.main(["--voice-id", "alloy"])


# ====================================================================== la recette entière contre un faux GPT-Live


class FakeLive:
    """Un faux GPT-Live au contrat du fil : démarre (écho daté), refuse une voix inconnue, délègue après assez d'audio,
    accuse chaque append et parle ensuite, ferme avec `usage.seconds`."""

    def __init__(self, provider: "FakeProvider") -> None:
        import asyncio
        self.provider, self.incoming, self.audio, self.delegated = provider, asyncio.Queue(), 0, False

    async def send_json(self, value):  # noqa: ANN001
        kind = value["type"]
        self.provider.sent.append(value)
        if kind == "session.start":
            voice = value["session"]["audio"]["output"]["voice"]
            if voice == {"id": recette.UNKNOWN_VOICE_ID}:
                self.push({"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_value",
                                                      "message": "voice not found"}})
                self.push(None)
                return
            self.push({"type": "session.started", "session": {"id": f"sess_{len(self.provider.sent)}",
                                                              "model": value["session"]["model"] + "-2026-11-20"}})
        elif kind == "session.input_audio.append":
            self.audio += 1
            if self.audio >= 5 and not self.delegated:
                self.delegated = True
                self.push({"type": "session.input_transcript.delta", "delta": recette.UTTERANCE,
                           "start_ms": 1, "end_ms": 2})
                self.push({"type": "session.delegation.created", "offset_ms": 900,
                           "delegation": {"id": "del_fake", "type": "delegation", "target": "client"}})
        elif kind.endswith(".append"):
            self.push({"type": kind.replace(".append", ".appended"), "client_event_id": value["event_id"],
                       "start_ms": 3, "end_ms": 4})
            if kind == "session.commentary.append":
                import base64
                self.push({"type": "session.output_transcript.delta", "delta": value["content"][:20],
                           "start_ms": 5, "end_ms": 6})
                self.push({"type": "session.output_audio.delta",
                           "delta": base64.b64encode(b"\x00\x30" * 2400).decode()})
        elif kind == "session.close":
            self.push({"type": "session.closed", "reason": "close_requested",
                       "session": {"id": self.provider.last_started(self)}, "usage": {"seconds": 3}})

    def push(self, value):  # noqa: ANN001
        if value and value.get("type") == "session.started":
            self.started_id = value["session"]["id"]
        self.incoming.put_nowait(value)

    async def receive_json(self):
        return await self.incoming.get()

    async def close(self) -> None:
        self.incoming.put_nowait(None)


class FakeProvider:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.created = 0

    def last_started(self, live: FakeLive) -> str:
        return live.started_id

    def connector(self, key: str):  # noqa: ANN201
        assert key == KEY

        async def connect():
            return FakeLive(self)

        return connect


def test_the_whole_recette_runs_against_a_fake_gpt_live_and_reports_without_the_key(tmp_path, monkeypatch, capsys):
    from jarvis.adapters import openai_live_frontend, openai_voices

    provider = FakeProvider()
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(openai_live_frontend, "aiohttp_live_connector", provider.connector)

    async def synthesize(key, text):  # noqa: ANN001
        assert key == KEY and text == recette.UTTERANCE
        return b"\x00\x20" * 24000  # une seconde

    async def create(self, name, description, script_hint=None):  # noqa: ANN001
        provider.created += 1
        return openai_voices.CreatedVoice("voice_fake_created", name, 1765200000, "gpt-live-1.1")

    monkeypatch.setattr(recette, "synthesize", synthesize)
    monkeypatch.setattr(openai_voices.OpenAIVoiceCreator, "create", create)
    out = tmp_path / "evidence"
    code = recette.main(["--steps", "all", "--create-voice", "--wait", "8", "--out", str(out)])
    printed = capsys.readouterr().out
    report = json.loads((out / "recette.json").read_text(encoding="utf-8"))
    steps = {step["step"]: step for step in report["steps"]}
    assert code == 0, [(s["step"], s["status"], s["failures"]) for s in report["steps"]]
    assert list(steps) == ["create-voice", *recette.STEPS]
    assert steps["create-voice"]["facts"]["voice_id"] == "voice_fake_created" and provider.created == 1
    session = steps["session"]["facts"]
    assert session["echoed_model"] == "gpt-live-1.1-2026-11-20" and session["echo_accepted_by_adapter"] is True
    assert session["billed_seconds"] == 3
    delegation = steps["delegation"]["facts"]
    assert delegation["delegations"] == ["del_fake"] and delegation["pa_turns"] == [recette.UTTERANCE]
    assert delegation["commentary_segments"] >= 2 and delegation["commentary_on_delegation"] is True
    assert delegation["commentary_max_utf8"] <= 450
    assert {row["status"] for row in delegation["delegation_timings"]} >= {"offered", "brain_turn_submitted",
                                                                           "pa_result"}
    custom = steps["custom-session"]["facts"]
    assert custom["voice_sent"] == {"id": "voice_fake_created"} and custom["performance_note_sent"] is True
    preview = steps["preview"]["facts"]
    assert preview["input_audio_sent"] is False and preview["audio_s"] > 0
    assert [row["delegation_id"] for row in preview["appends"]] == [None]
    assert (out / preview["wav"]).is_file()
    unknown = steps["unknown-voice"]["facts"]
    assert unknown["attempts"][0]["voice_sent"] == {"id": recette.UNKNOWN_VOICE_ID}
    assert unknown["attempts"][0]["errors"][0]["code"] == "invalid_value" and unknown["fallback_started"] is True
    assert unknown["refused_event"]["fallback"]["voice"] == recette.FALLBACK_VOICE
    for path in (out / "recette.json", out / "recette.md"):
        assert KEY not in path.read_text(encoding="utf-8")
    assert KEY not in printed
    # Relancée, la recette ne recrée pas la voix : elle la reprend de l'inventaire du bac à sable.
    assert recette.main(["--create-voice", "--out", str(out)]) == 0
    assert provider.created == 1
    again = json.loads((out / "recette.json").read_text(encoding="utf-8"))["steps"][0]
    assert again["status"] == "reused" and again["facts"]["voice_id"] == "voice_fake_created"
