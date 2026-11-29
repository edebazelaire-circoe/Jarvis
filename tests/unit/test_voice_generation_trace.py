"""`voice.assistant.generated` : ce que la voix a généré, réflexe et réponse, sans texte par défaut.

Handoff `maestro-latency-navigation-home-app-store`, Slice 01, PM-D2. Production
composition: real low-level adapter, canonical frontend, facade, dispatcher and
Core voice ledger; only the provider wire is a double. The provider streams are
synthetic scenarios (a reflex repeated inside one generation, a brain answer),
not provider facts.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json

import pytest

from jarvis.adapters.jsonl_history import JsonlHistoryStore
from jarvis.adapters.openai_realtime import OUTPUT_ID_METADATA_KEY, SPEECH_ID_METADATA_KEY
from jarvis.adapters.sqlite_state import SQLiteStateRepository
from jarvis.core.v2_services import ConversationService
from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.domain.v2 import SpeechRequest
from jarvis.domain.voice_events import (
    AssistantAudioChunk, AssistantGenerationFinished, AssistantTranscriptCompleted, VoiceEvent,
    VoiceGenerationStatus, VoiceUsageSource, VoiceUsageUpdated,
)
from jarvis.domain.voice_frontend import VoiceAudioChunk, VoiceCorrelation, VoiceObservation
from jarvis.domain.voice_playback import VoiceAudioPart
from jarvis.runtime.realtime_frontend_session import RealtimeFrontendSession
from jarvis.runtime.voice_generation_trace import (
    GENERATED_KIND, MAX_OUTPUTS, TEXT_LIMIT, VoiceGenerationTrace, repeated_sentences,
)
from jarvis.v2_config import VOICE_TRACE_TEXT_ENV, voice_trace_text_enabled
from tests.unit.test_realtime_frontend_adapter import started
from tests.unit.test_realtime_frontend_pipeline import LedgerClient, until
from tests.unit.test_voice_duplex import RecordingJournal

REFLEX = "Je prends un instant pour examiner cela."
#: 200 ms of 24 kHz PCM16 per delta.
DELTA = base64.b64encode(bytes(9600)).decode()


async def facade_rig(tmp_path, *, trace_text=False):
    state = SQLiteStateRepository(tmp_path / "state.db")
    await state.initialize()
    conversations = ConversationService(state, JsonlHistoryStore(tmp_path / "history"))
    conversation = await conversations.create()
    client = LedgerClient(VoiceLedgerService(conversations))
    frontend, wire = await started()
    facade = RealtimeFrontendSession(frontend, "session", trace_text=trace_text)
    journal = RecordingJournal()
    await facade.attach_core(client, conversation.id, journal=journal)
    received = asyncio.Queue()

    async def consume():
        async for event in facade.events():
            received.put_nowait(event)

    reader = asyncio.create_task(consume())

    async def close():
        await facade.close()
        await asyncio.gather(reader, return_exceptions=True)
        await state.close()

    return facade, wire, journal, received, conversation.id, close


def stream_message(wire, response_id, item_id, transcript, *, deltas, output_index=0):
    wire.push(type="response.output_item.added", response_id=response_id, item={"id": item_id, "type": "message"})
    for _ in range(deltas):
        wire.push(type="response.output_audio.delta", response_id=response_id, item_id=item_id, content_index=0,
                  output_index=output_index, delta=DELTA)
    wire.push(type="response.output_audio.done", response_id=response_id, item_id=item_id, content_index=0,
              output_index=output_index)
    wire.push(type="response.output_audio_transcript.done", response_id=response_id, item_id=item_id,
              content_index=0, output_index=output_index, transcript=transcript)


def message_item(item_id, transcript):
    return {"id": item_id, "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_audio", "transcript": transcript}]}


def generated(journal):
    return [event["data"] for event in journal.of(GENERATED_KIND)]


async def test_a_reflex_repeated_inside_one_generation_is_one_line_with_two_audio_items(tmp_path):
    """H1 reproduced: one provider response, two audio items, the same sentence twice, played in full."""
    facade, wire, journal, events, conversation_id, close = await facade_rig(tmp_path)
    try:
        output_id = await facade.speak_reflex(transcript="Compare les prix", output_id="reflex-1", correlation_id="turn-1")
        [create] = [item for item in wire.sent if item["type"] == "response.create"]
        assert create["response"]["max_output_tokens"] == 120, "the provider cap is on the wire"

        wire.push(type="response.created", response={"id": "resp-reflex", "metadata": {OUTPUT_ID_METADATA_KEY: output_id}})
        stream_message(wire, "resp-reflex", "item-a", REFLEX, deltas=10)
        stream_message(wire, "resp-reflex", "item-b", REFLEX, deltas=10, output_index=1)
        wire.push(type="response.done", response={
            "id": "resp-reflex", "status": "completed", "metadata": {OUTPUT_ID_METADATA_KEY: output_id},
            "usage": {"output_tokens": 120},
            "output": [message_item("item-a", REFLEX), message_item("item-b", REFLEX)]})
        await until(events, "realtime.response_done")
    finally:
        await close()

    [line] = generated(journal)
    assert line == {
        "conversation_id": conversation_id, "session_id": "session", "output_id": "reflex-1", "speech_id": None,
        "response_id": "resp-reflex", "item_id": "item-a", "content_index": 0, "correlation_id": "turn-1",
        "turn_id": None, "work_id": None, "provenance": "surface.reflex", "status": "completed", "inventory": "final",
        "audio_items": 2, "audio_parts": 2,
        "parts": [{"item_id": "item-a", "content_index": 0, "chars": len(REFLEX), "words": 7},
                  {"item_id": "item-b", "content_index": 0, "chars": len(REFLEX), "words": 7}],
        "chars": 2 * len(REFLEX), "words": 14, "requested_chars": None, "requested_words": None,
        "repeated_sentences": 1,
        "audio_ms": 4000, "audio_bytes": 192000, "output_tokens": 120,
        "monotonic_ms": line["monotonic_ms"], "text_included": False,
    }
    # Privacy default: nothing of what was said reaches the journal.
    assert "examiner" not in json.dumps(journal.events, ensure_ascii=False)


async def test_the_brain_answer_line_carries_its_speech_identity_and_requested_length(tmp_path):
    facade, wire, journal, events, _conversation_id, close = await facade_rig(tmp_path)
    answer = "Votre prochain rendez-vous est demain à neuf heures."
    request = SpeechRequest(conversation_id="conversation", text=answer, correlation_id="turn-2", work_id="brain-turn:turn-2")
    try:
        output_id = await facade.speak(request, output_id="answer-1")
        [create] = [item for item in wire.sent if item["type"] == "response.create"]
        assert "max_output_tokens" not in create["response"], "the useful answer is never capped"
        metadata = {OUTPUT_ID_METADATA_KEY: output_id, SPEECH_ID_METADATA_KEY: request.id}
        wire.push(type="response.created", response={"id": "resp-answer", "metadata": metadata})
        stream_message(wire, "resp-answer", "item-c", "D'accord. " + answer, deltas=3)
        wire.push(type="response.done", response={"id": "resp-answer", "status": "completed", "metadata": metadata,
                                                  "output": [message_item("item-c", "D'accord. " + answer)]})
        await until(events, "realtime.response_done")
    finally:
        await close()

    [line] = generated(journal)
    assert (line["provenance"], line["speech_id"], line["output_id"], line["response_id"]) == (
        "brain.speech", request.id, "answer-1", "resp-answer")
    assert (line["correlation_id"], line["work_id"]) == ("turn-2", "brain-turn:turn-2")
    assert (line["requested_chars"], line["requested_words"]) == (len(answer), len(answer.split()))
    # H2 made visible without any text: the surface said more than the brain asked (one word here;
    # the runbook flags two or more, and confirms with the text diagnostic).
    assert line["chars"] - line["requested_chars"] == len("D'accord. ")
    assert line["words"] - line["requested_words"] == 1
    assert (line["audio_items"], line["repeated_sentences"], line["audio_ms"]) == (1, 0, 600)


async def test_the_local_diagnostic_setting_adds_the_bounded_text_only(tmp_path):
    facade, wire, journal, events, _conversation_id, close = await facade_rig(tmp_path, trace_text=True)
    long_text = "Une phrase assez longue pour dépasser la borne. " * 20
    try:
        output_id = await facade.speak_reflex(transcript="Compare", output_id="reflex-2", correlation_id="turn-3")
        wire.push(type="response.created", response={"id": "resp-2", "metadata": {OUTPUT_ID_METADATA_KEY: output_id}})
        stream_message(wire, "resp-2", "item-a", REFLEX, deltas=1)
        stream_message(wire, "resp-2", "item-b", long_text, deltas=1, output_index=1)
        wire.push(type="response.done", response={"id": "resp-2", "status": "completed",
                                                  "output": [message_item("item-a", REFLEX), message_item("item-b", long_text)]})
        await until(events, "realtime.response_done")
    finally:
        await close()

    [line] = generated(journal)
    assert line["text_included"] is True and line["text_truncated"] is True
    assert len(line["text"]) == TEXT_LIMIT
    assert line["text"].startswith(REFLEX + " | Une phrase assez longue"), "the part boundary stays visible"


async def test_a_cancelled_reflex_is_traced_from_what_the_stream_showed(tmp_path):
    facade, wire, journal, events, _conversation_id, close = await facade_rig(tmp_path)
    try:
        output_id = await facade.speak_reflex(transcript="Compare", output_id="reflex-3", correlation_id="turn-4")
        wire.push(type="response.created", response={"id": "resp-3", "metadata": {OUTPUT_ID_METADATA_KEY: output_id}})
        wire.push(type="response.output_item.added", response_id="resp-3", item={"id": "item-a", "type": "message"})
        wire.push(type="response.output_audio.delta", response_id="resp-3", item_id="item-a", content_index=0, delta=DELTA)
        # Cut by the cap or by a barge-in: no completed inventory, no transcript.
        wire.push(type="response.done", response={"id": "resp-3", "status": "incomplete",
                                                  "status_details": {"reason": "max_output_tokens"}})
        await until(events, "realtime.response_done")
    finally:
        await close()

    [line] = generated(journal)
    assert (line["status"], line["inventory"], line["audio_items"], line["audio_ms"]) == ("incomplete", "stream", 1, 200)
    assert line["chars"] is None and line["words"] is None and line["repeated_sentences"] is None


def event(payload, *, output_id="out", sequence=1):
    return VoiceEvent(f"event-{sequence}", sequence, VoiceCorrelation("session", output_id=output_id),
                      VoiceObservation(datetime.now(timezone.utc), 5_000_000),
                      payload)


def test_usage_is_split_per_response_and_memory_stays_bounded():
    trace = VoiceGenerationTrace()
    trace.observe(event(VoiceUsageUpdated(VoiceUsageSource.PROVIDER_SNAPSHOT, output_tokens=80), output_id="first"))
    first = trace.observe(event(AssistantGenerationFinished(VoiceGenerationStatus.COMPLETED, ()), output_id="first"))
    trace.observe(event(VoiceUsageUpdated(VoiceUsageSource.PROVIDER_SNAPSHOT, output_tokens=200), output_id="second"))
    second = trace.observe(event(AssistantGenerationFinished(VoiceGenerationStatus.COMPLETED, ()), output_id="second"))
    assert (first["output_tokens"], second["output_tokens"], first["monotonic_ms"]) == (80, 120, 5)

    part = VoiceAudioPart("item", 0)
    for index in range(MAX_OUTPUTS + 40):
        trace.observe(event(AssistantAudioChunk(VoiceAudioChunk(bytes(48)), part), output_id=f"o{index}"))
        trace.observe(event(AssistantTranscriptCompleted(f"t{index}", "Oui.", part), output_id=f"o{index}"))
    assert len(trace._outputs) == MAX_OUTPUTS


def test_repeated_sentences_compare_normalized_sentences():
    assert repeated_sentences(["Je regarde ça. Je regarde ça !"]) == 1
    assert repeated_sentences(["Je regarde ça.", "je REGARDE ca"]) == 1
    assert repeated_sentences(["Un instant.", "Voici la réponse."]) == 0


@pytest.mark.parametrize(("raw", "expected"), [(None, False), ("", False), ("0", False), ("1", True), ("oui", True)])
def test_the_text_diagnostic_is_off_unless_explicitly_on(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv(VOICE_TRACE_TEXT_ENV, raising=False)
    else:
        monkeypatch.setenv(VOICE_TRACE_TEXT_ENV, raw)
    assert voice_trace_text_enabled() is expected


async def test_the_facade_keeps_the_diagnostic_flag_and_forwards_the_reflex_cap(monkeypatch):
    from jarvis.adapters.openai_realtime import OpenAIRealtimeSession
    from tests.unit.test_realtime_frontend_adapter import Wire

    captured, wire = {}, Wire()

    async def fake_connect(**kwargs):
        captured.update(kwargs)
        wire.push(type="session.updated", session={"id": "provider", "instructions": kwargs["instructions_override"]})
        return OpenAIRealtimeSession(wire, object(), owns_http=False,
                                     reflex_max_output_tokens=kwargs.get("reflex_max_output_tokens"))

    monkeypatch.setattr(OpenAIRealtimeSession, "connect", staticmethod(fake_connect))
    facade = await RealtimeFrontendSession.connect(context={}, api_key="k", model="gpt-realtime-2.1-mini", voice="cedar",
                                                   continuous_brain=True, trace_text=True, reflex_max_output_tokens=80)
    try:
        # The diagnostic flag stays in the facade; the provider adapter never sees it.
        assert "trace_text" not in captured and captured["reflex_max_output_tokens"] == 80
        assert facade._generation_trace.include_text is True
    finally:
        await facade.close()


def test_the_voice_composition_hands_the_diagnostic_flag_to_the_openai_surface():
    from tests.unit.test_surface_reflex_policy import _connect_keywords

    assert _connect_keywords("_run_voice_v2", "RealtimeFrontendSession")["trace_text"] == "trace_text"


async def test_a_broken_trace_is_journaled_and_never_stops_the_voice(tmp_path):
    facade, wire, journal, events, _conversation_id, close = await facade_rig(tmp_path)

    def broken(_event):
        raise RuntimeError("trace bug")

    facade._generation_trace.observe = broken
    try:
        wire.push(type="response.created", response={"id": "resp-x"})
        wire.push(type="response.done", response={"id": "resp-x", "status": "completed", "output": []})
        await until(events, "realtime.response_done")  # the bridge still receives the provider end
    finally:
        await close()

    failures = [event for event in journal.events if event["kind"] == "voice.assistant.generated_failed"]
    assert failures and failures[0]["level"] == "warning"
    assert failures[0]["data"]["code"] == "generation_trace_failed" and failures[0]["data"]["exception_type"] == "RuntimeError"
    assert not journal.of(GENERATED_KIND)
