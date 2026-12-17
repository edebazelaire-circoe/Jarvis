#!/usr/bin/env python3
"""Maestro session review (task `maestro-fluid-conversation`, Slice 09 - supervision).

One command turns a live Maestro session into a Markdown (or JSON) review an agent can judge end to end:

    python scripts/maestro_session_review.py                              # last launch of runtime/trace.jsonl
    python scripts/maestro_session_review.py --launch -2 --out review.md
    python scripts/maestro_session_review.py --since 2026-12-16T11:31Z --until 2026-12-16T11:50Z --json

Read-only. It builds on `scripts/maestro_conversation_report.py` (same parsing, same latency measures: it imports it,
it does not fork it) and adds, in order: the conversation transcript (person vs voice, delegations, PA answers, progress
points, Speech publications, barge-ins, truncations), the orb / voice state timeline, the PA turns joined with the
Symphonia run journals, the anomaly detectors, and the scorecard against the Task acceptance.

Data sources (all optional but the Jarvis trace; a missing one is said in the review, never guessed):

* Jarvis trace            `runtime/trace.jsonl` of the Jarvis checkout (`--trace`);
* Symphonia run journals  `<symphonia>/local_project/artifacts/agent-runs/assistant-<turn_id>/events.jsonl` (+ `final_answer.md`),
                          joined to a delegation by `core.brain.symphonia.turn_dispatched.turn_id`; Speech-brain runs
                          are `event-<agent>-<YYYYMMDDHHMMSSffffff>` (UTC), delegated missions `dm_<id>-t<n>`;
* Symphonia server log    `<symphonia>/logdir/observability/app-sessions/*.jsonl` (warnings and errors of the window).

`--symphonia` points at the Symphonia checkout (default: `$SYMPHONIA_ROOT`, else `C:\\Projects\\AI\\Symphonia`);
`--no-symphonia` skips every Symphonia source. See `docs/maestro-supervision.md`.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import statistics
import sys
from typing import Any, Iterable

# --------------------------------------------------------------------------- reuse of the latency bench

_BENCH_PATH = Path(__file__).resolve().with_name("maestro_conversation_report.py")
_spec = importlib.util.spec_from_file_location("maestro_conversation_report", _BENCH_PATH)
bench = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("maestro_conversation_report", bench)
_spec.loader.exec_module(bench)  # type: ignore[union-attr]

DEFAULT_TRACE = bench.DEFAULT_TRACE
DEFAULT_SYMPHONIA = Path(os.environ.get("SYMPHONIA_ROOT") or r"C:\Projects\AI\Symphonia")

# --------------------------------------------------------------------------- thresholds (documented in the doc)

#: A person utterance this long, with no delegation and no substantive voice answer, is a lost request (D2).
SUBSTANTIAL_PERSON_CHARS = 60
#: What counts as a substantive voice answer to a person utterance (D2), and how long the voice has to give it.
SUBSTANTIVE_VOICE_CHARS = 80
ANSWER_WINDOW_S = 25.0
#: Person fragments closer than this are one utterance when reassembled.
UTTERANCE_MERGE_GAP_S = 6.0
#: Choppy turn-taking (D3): short person fragments answered one by one, each within this gap, at least this many times.
CHOPPY_FRAGMENT_CHARS = 25
CHOPPY_GAP_S = 4.0
CHOPPY_MIN_CLUSTER = 3
#: Long silence (D5): person end of speech to first voice sound, and PA done to spoken.
SILENCE_FIRST_SOUND_S = 4.0
SILENCE_PA_TO_SPOKEN_S = 3.0
#: Orb thinking with the voice silent (D6). Since S8 the orb falls back to `waiting` after `THINKING_BRAIN_GRACE_S` (3 s) while only
#: the PA works: a silent `thinking` stretch beyond grace + 1 s means the fallback did not happen.
THINKING_BRAIN_GRACE_S = 3.0
ORB_SILENT_THINKING_MIN_S = THINKING_BRAIN_GRACE_S + 1.0
#: PA turn timings (D11).
PA_DISPATCH_SLOW_S = 3.0
PA_TURN_SLOW_S = 15.0
#: Targets of the Task (README § Acceptance).
FIRST_CONTENT_P50_S, FIRST_CONTENT_P95_S = 15.0, 30.0
PROGRESS_REQUIRED_AFTER_S = 10.0
MIN_EXCHANGES = 10

FRAGMENT_CAP = 12  # evidence lines printed per detector
#: S12 (the voice only converses): a person turn must reach the brains within this time of its end (quiet 1.2 s + send), D17.
UTTERANCE_SENT_WITHIN_S = 8.0
#: S12: a cut-to-accepted time above this is a slow hand-over to Core (D17).
UTTERANCE_SLOW_MS = 3000
#: S12: a Speech SPEAK / verbatim publication queued for the voice must be said within this time, else D18.
SPEAK_SAID_WITHIN_S = 120.0
#: S16d memory detectors (D23 repetition, D24 stale context at open, D25 observation fidelity).
REPEAT_MIN_CHARS = 40
REPEAT_OVERLAP = 0.6
OPEN_FLOOD_CHARS = 6000
#: Jarvis posts a batch of voice outputs this soon after a session stop = the « estimated flush at close » (the voice was blind to its own answers).
CLOSE_FLUSH_WINDOW_S = 3.0
#: S16d: a voice turn this short, with no relayed answer after it, is a bare filler (« Je regarde. », « J'y pense. ») (D22).
BARE_FILLER_MAX_CHARS = 25  # « Je regarde ça pour vous. » = 24
BARE_FILLER_ANSWER_WITHIN_S = 30.0  # S16e : un « je regarde ça » suivi d'une réponse relayée sous ~30 s n'est pas une impasse
#: S13 (the voice never cuts the person): same value as `jarvis.runtime.floor_guard.FLOOR_HOLD_S`. The voice starting to answer this
#: soon after the person's last transcribed word talks over them (D19). Measured on the 2026-12-17 trace: `quiet_ms` 360-399 on the
#: `voice_answered` utterances.
FLOOR_HOLD_S = 0.9
#: S13: utterance-lane PA turns (Symphonia Home runs): a run starting within this long after an utterance was handed over belongs to it.
UTTERANCE_RUN_JOIN_S = 25.0


# --------------------------------------------------------------------------- small helpers


def _t(event: dict[str, Any]) -> datetime:
    return event["_t"]


def _hms(moment: datetime | None) -> str:
    return "-" if moment is None else moment.astimezone(timezone.utc).strftime("%H:%M:%S.") + f"{moment.microsecond // 1000:03d}"


def _secs(later: datetime | None, earlier: datetime | None) -> float | None:
    return None if later is None or earlier is None else round((later - earlier).total_seconds(), 3)


def _f(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _cut(text: Any, size: int = 160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def _cell(text: Any, size: int = 160) -> str:
    return _cut(text, size).replace("|", "\\|")


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", str(text or "").lower()).strip()


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(timezone.utc).isoformat()


def _kind(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [event for event in events if event["kind"] == kind]


# --------------------------------------------------------------------------- exchange timing

#: Rough speaking rate used to place the start of a person's speech when the trace only gives its length.
SPEECH_CHARS_PER_S = 14.0


def exchange_timings(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """When each `voice.live.exchange` really happened (keyed by `id(event)`).

    The record is journaled at CLOSE, which can be long after the last activity (a delegated exchange closes when the PA
    answers, 35 s later in the 2026-12-16 session). Slice 09 records `started_ago_ms` / `ended_ago_ms` / `user_ended_ago_ms`:
    exact. Older traces: a delegated exchange is anchored on its `voice.live.delegation offered` (the person's speech ends
    there, the voice's acknowledgement follows), the others on `ts - duration_ms`. `source` says which was used.
    """

    offered: dict[str, datetime] = {}
    for event in events:
        if event["kind"] == "voice.live.delegation" and event["data"].get("status") == "offered" and event["data"].get("delegation_id"):
            offered.setdefault(str(event["data"]["delegation_id"]), _t(event))
    out: dict[int, dict[str, Any]] = {}
    for event in _kind(events, "voice.live.exchange"):
        data, closed = event["data"], _t(event)
        duration = float(data.get("duration_ms") or 0) / 1000.0
        chars = int(data.get("user_chars") or len(str(data.get("user_text") or "")))
        if data.get("started_ago_ms") is not None:
            start = closed - timedelta(milliseconds=float(data["started_ago_ms"]))
            end = closed - timedelta(milliseconds=float(data.get("ended_ago_ms") or 0))
            user_end = closed - timedelta(milliseconds=float(data["user_ended_ago_ms"])) if data.get("user_ended_ago_ms") is not None else None
            source = "exact"
        else:
            anchors = [offered[i] for i in (data.get("delegation_ids") or []) if i in offered and 0 <= (closed - offered[i]).total_seconds() <= 600]
            if anchors:
                user_end = min(anchors)
                start = user_end - timedelta(seconds=min(max(chars / SPEECH_CHARS_PER_S, 0.5), max(duration, 0.5)))
                end = max(closed - timedelta(seconds=0), user_end)
                source = "anchored on delegation"
            else:
                start, end, user_end, source = closed - timedelta(seconds=duration), closed, None, "ts - duration"
        if user_end is None and chars:
            user_end = start + timedelta(seconds=min(max(chars / SPEECH_CHARS_PER_S, 0.5), max(duration, 0.5)))
        voice_at = (user_end or start) + timedelta(milliseconds=float(data.get("response_ms") or 0)) if source != "exact" else start + timedelta(milliseconds=float(data.get("response_ms") or 0))
        out[id(event)] = {"start": start, "end": end, "user_end": user_end, "voice_at": voice_at, "source": source}
    return out


# --------------------------------------------------------------------------- person utterances


def person_utterances(events: list[dict[str, Any]], timings: dict[int, dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """The person's words, reassembled across fragments, with the source they came from.

    Preferred source: `voice.live.user_turn` (Slice 09 log: the whole turn). Older traces have no such event: the words
    are then rebuilt from the cumulative `voice.live.request_boundary` snapshots (the longest of a growing chain) and the
    `voice.live.exchange.user_text` pieces they do not already contain - complete as far as the trace allows, said so.
    """

    pieces: list[dict[str, Any]] = []
    turns = _kind(events, "voice.live.user_turn")
    if turns:
        source = "user_turn"
        for event in turns:
            data = event["data"]
            end = _t(event)
            speech_s = (data.get("speech_ms") or 0) / 1000.0
            pieces.append({"start": end - timedelta(seconds=max(speech_s, 0.2)), "end": end, "text": str(data.get("text") or ""),
                           "chars": int(data.get("chars") or 0), "n": 1, "model_audio_age_ms": data.get("model_audio_age_ms_at_start")})
    else:
        source = "request_boundary+exchange"
        chains: list[dict[str, Any]] = []
        boundaries = sorted((e for e in events if e["kind"] == "voice.live.request_boundary" and e["data"].get("text")), key=_t)
        for event in boundaries:
            text = str(event["data"]["text"])
            last = chains[-1] if chains else None
            if last is not None and text.startswith(last["text"].strip()) and (_t(event) - last["end"]).total_seconds() <= 120:
                last["text"], last["end"] = text, _t(event)
                last["n"] += 1
            else:
                chains.append({"start": _t(event) - timedelta(seconds=1.5), "end": _t(event), "text": text, "n": 1})
        pieces.extend({**chain, "chars": len(chain["text"])} for chain in chains)
        covered = " ".join(_norm(chain["text"]) for chain in chains)
        for event in _kind(events, "voice.live.exchange"):
            text = str(event["data"].get("user_text") or "")
            if not text.strip():
                continue
            timing = timings[id(event)]
            if _norm(text) and _norm(text) in covered:
                continue
            pieces.append({"start": timing["start"], "end": timing["user_end"] or timing["start"] + timedelta(seconds=1.5), "text": text, "chars": len(text), "n": 1})
    pieces.sort(key=lambda piece: piece["start"])
    merged: list[dict[str, Any]] = []
    for piece in pieces:
        last = merged[-1] if merged else None
        if last is not None and (piece["start"] - last["end"]).total_seconds() <= UTTERANCE_MERGE_GAP_S:
            joined = piece["text"] if piece["text"].strip().startswith(last["text"].strip()) else f"{last['text']} {piece['text']}"
            last.update(text=" ".join(joined.split()), end=max(last["end"], piece["end"]), n=last["n"] + piece["n"])
            last["chars"] = len(last["text"])
            ages = [age for age in (last.get("model_audio_age_ms"), piece.get("model_audio_age_ms")) if age is not None]
            last["model_audio_age_ms"] = min(ages) if ages else None
        else:
            merged.append(dict(piece))
    return merged, source


# --------------------------------------------------------------------------- Symphonia run journals


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(value, dict):
                        rows.append(value)
    except OSError:
        pass
    return rows


def _at(row: dict[str, Any]) -> datetime | None:
    value = row.get("at")
    try:
        return bench.parse_ts(value) if value else None
    except ValueError:
        return None


def summarise_run(run_dir: Path) -> dict[str, Any]:
    """One Symphonia agent run (`events.jsonl`): model, effort, passes + timing, tool calls with durations, total."""

    rows = _read_jsonl(run_dir / "events.jsonl")
    out: dict[str, Any] = {"run": run_dir.name, "found": bool(rows)}
    if not rows:
        return out
    start = next((r for r in rows if r.get("event") == "run_start"), None)
    end = next((r for r in rows if r.get("event") == "run_end"), None)
    out["agent"] = (start or {}).get("agent_id")
    out["start"], out["end"] = _iso(_at(start) if start else None), _iso(_at(end) if end else None)
    out["status"] = (end or {}).get("status")
    out["steps"] = (end or {}).get("steps")
    out["total_s"] = _secs(_at(end) if end else None, _at(start) if start else None)
    model = None
    for row in rows:
        conv = row.get("provider_conversation") or {}
        payload = conv.get("payload") or {}
        if payload.get("model"):
            model = payload["model"]
            break
    seam = next((r for r in rows if (r.get("provider_conversation") or {}).get("event") == "seam_opened"), None)
    out["model"] = model
    out["model_key"] = ((seam or {}).get("provider_conversation", {}).get("identity") or {}).get("model_key")
    profile = next((r.get("reasoning_profile") for r in rows if r.get("event") == "reasoning_profile_resolved"), None) or {}
    out["reasoning"] = {"requested": profile.get("requested"), "effective": profile.get("effective"),
                        "provider_value": profile.get("provider_value"), "argv": profile.get("argv")}
    passes: list[dict[str, Any]] = []
    for row in rows:
        if row.get("event") == "provider_pass_planned":
            plan = row.get("provider_pass") or {}
            timing = plan.get("timing") or {}
            passes.append({"step": row.get("step"), "mode": plan.get("mode"), "resume_bytes": plan.get("resume_bytes"),
                           "prompt_bytes": plan.get("prompt_bytes"), "wall_ms": timing.get("wall_ms"), "cli_ms": timing.get("cli_ms"),
                           "outside_cli_ms": timing.get("outside_cli_ms"), "prepare_ms": timing.get("prepare_ms"),
                           "has_timing": bool(timing)})
    out["passes"] = passes
    #: Runs of older harnesses plan no `provider_pass_planned`: `model_call` is then the count of model passes (S13).
    out["model_calls"] = sum(1 for r in rows if r.get("event") == "model_call")
    for key in ("wall_ms", "cli_ms", "outside_cli_ms", "prepare_ms"):
        values = [p[key] for p in passes if isinstance(p.get(key), (int, float))]
        out[f"sum_{key}"] = round(sum(values), 1) if values else None
    parsed = [(r, _at(r)) for r in rows if r.get("event") == "parsed"]
    tools: list[dict[str, Any]] = []
    for row in rows:
        if row.get("event") == "tool_executed":
            moment = _at(row)
            before = [at for (_, at) in parsed if at and moment and at <= moment]
            tools.append({"tool": row.get("tool"), "ok": row.get("ok"), "refusal": row.get("refusal_code") or None,
                          "step": row.get("step"), "approx_ms": round((moment - before[-1]).total_seconds() * 1000) if before and moment else None})
    out["tool_calls"] = tools
    out["invalid_output_retries"] = [{"step": r.get("step"), "reason_code": r.get("reason_code")} for r in rows if r.get("event") == "invalid_output_retry"]
    out["delegated_missions"] = [r.get("mission_id") for r in rows if r.get("event") == "delegated_mission_created"]
    answer = run_dir / "final_answer.md"
    try:
        out["final_answer"] = answer.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        out["final_answer"] = None
    return out


def list_event_runs(runs_root: Path, begin: datetime | None, end: datetime | None) -> list[Path]:
    """Speech-brain (`event-<agent>-<stamp>`) run directories started inside the window, by name (UTC stamp)."""

    found: list[tuple[datetime, Path]] = []
    try:
        names = list(runs_root.iterdir())
    except OSError:
        return []
    for path in names:
        match = re.fullmatch(r"event-.+-(\d{14})\d{6}", path.name)
        if not match:
            continue
        try:
            moment = datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if (begin is None or moment >= begin) and (end is None or moment < end):
            found.append((moment, path))
    return [path for _, path in sorted(found)]


def list_utterance_runs(runs_root: Path, begin: datetime | None, end: datetime | None) -> list[dict[str, Any]]:
    """S13: PA runs of the utterance lane = Home `assistant-<turn_id>` runs of reason `conversation_turn` started in the window.

    The directory mtime pre-filters (the folder holds thousands of runs; it never predates the run's start), the `run_start` row of `events.jsonl` decides."""

    found: list[dict[str, Any]] = []
    try:
        names = list(runs_root.iterdir())
    except OSError:
        return []
    low = None if begin is None else begin.timestamp() - 3600
    for path in names:
        if not path.name.startswith("assistant-"):
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if low is not None and mtime < low:
            continue  # a run directory is written during the run: older than the window means not in it
        rows = _read_jsonl(path / "events.jsonl")
        start = next((r for r in rows if r.get("event") == "run_start"), None)
        moment = _at(start) if start else None
        if start is None or moment is None or (begin and moment < begin) or (end and moment >= end):
            continue
        if ((start.get("instance") or {}).get("reason_kind")) != "conversation_turn":
            continue
        found.append({"turn_id": path.name[len("assistant-"):], "start": moment, "summary": summarise_run(path)})
    return sorted(found, key=lambda r: r["start"])


def join_utterance_lane(events: list[dict[str, Any]], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """S13: each utterance-lane PA run with the utterances it handled, joined by time and utterance id.

    `core.brain.symphonia.utterance.sent` (`task` started / grouped) is the hand-over to Symphonia: the `started` one opens a run
    (the run starts within `UTTERANCE_RUN_JOIN_S` after it), the `grouped` ones sent while a run is open join it."""

    sent = sorted(_kind(events, "core.brain.symphonia.utterance.sent"), key=_t)
    queued = {str(e["data"].get("utterance_id")): _t(e) for e in _kind(events, "core.brain.symphonia.utterance.queued")}
    lane: list[dict[str, Any]] = []
    for index, run in enumerate(runs):
        until = runs[index + 1]["start"] if index + 1 < len(runs) else None
        opener = None
        for e in sent:
            if e["data"].get("task") == "started" and _t(e) <= run["start"] + timedelta(seconds=1) \
                    and run["start"] - _t(e) <= timedelta(seconds=UTTERANCE_RUN_JOIN_S):
                opener = e
        members = []
        if opener is not None:
            members.append(opener)
            members += [e for e in sent if e is not opener and _t(e) >= _t(opener)
                        and (until is None or _t(e) < until) and e["data"].get("task") == "grouped"]
        ids = [str(e["data"].get("utterance_id")) for e in members]
        cut = min((queued[i] for i in ids if i in queued), default=None)
        summary = run["summary"]
        lane.append({"turn_id": run["turn_id"], "run": summary.get("run"), "start": run["start"], "total_s": summary.get("total_s"),
                     "status": summary.get("status"), "model": summary.get("model"), "passes": len(summary.get("passes") or []),
                     "utterance_ids": ids, "utterance_cut": cut,
                     "cut_to_run_s": _secs(run["start"], cut), "summary": summary})
    return lane


def server_log_problems(symphonia: Path, begin: datetime | None, end: datetime | None) -> dict[str, Any]:
    """Warnings / errors of the Symphonia server log inside the window, grouped by message."""

    folder = symphonia / "logdir" / "observability" / "app-sessions"
    result: dict[str, Any] = {"folder": str(folder), "available": folder.is_dir(), "groups": [], "total": 0}
    if not folder.is_dir():
        return result
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(folder.glob("app_*.jsonl")):
        stamp = re.match(r"app_(\d{4}-\d{2}-\d{2})_(\d{6})", path.name)
        if stamp and end is not None:
            try:
                opened = datetime.strptime(stamp.group(1) + stamp.group(2), "%Y-%m-%d%H%M%S").replace(tzinfo=timezone.utc)
            except ValueError:
                opened = None
            if opened is not None and opened >= end:
                continue
        for row in _read_jsonl(path):
            severity = str(row.get("severity") or "").lower()
            if severity not in {"warning", "warn", "error", "critical"}:
                continue
            try:
                moment = bench.parse_ts(row.get("occurredAt"))
            except (ValueError, TypeError):
                continue
            if (begin and moment < begin) or (end and moment >= end):
                continue
            key = (severity, _cut(row.get("message"), 120))
            group = groups.setdefault(key, {"severity": severity, "message": key[1], "channel": row.get("channel"), "count": 0, "first": moment, "last": moment})
            group["count"] += 1
            group["last"] = moment
            result["total"] += 1
    result["groups"] = sorted(groups.values(), key=lambda g: -g["count"])
    return result


# --------------------------------------------------------------------------- delegations (joined view)


def build_delegations(events: list[dict[str, Any]], report: dict[str, Any], runs_root: Path | None) -> list[dict[str, Any]]:
    """One record per delegated request: trace stages, texts, speech outcome, and the joined Symphonia run."""

    by_corr: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        cid = event["data"].get("correlation_id")
        if cid:
            by_corr[str(cid)].append(event)
    stopped: dict[str, list[datetime]] = defaultdict(list)
    for event in _kind(events, "live.lifecycle.stopped"):
        stopped[str(event["data"].get("session_id") or "")].append(_t(event))
    out: list[dict[str, Any]] = []
    request_rows = {row["correlation_id"]: row for row in report["requests"]}
    for event in events:
        data = event["data"]
        if event["kind"] != "voice.live.delegation" or data.get("status") != "brain_turn_submitted":
            continue
        cid = str(data.get("correlation_id") or "")
        related = sorted(by_corr.get(cid, []), key=_t)
        submitted = _t(event)

        def first(kind: str, predicate=lambda e: True, after: datetime | None = None):
            return next((e for e in related if e["kind"] == kind and predicate(e) and (after is None or _t(e) >= after)), None)

        offered = first("voice.live.delegation", lambda e: e["data"].get("status") == "offered")
        started = _t(offered) if offered else submitted
        dispatched = first("core.brain.symphonia.turn_dispatched")
        completed = first("core.brain.symphonia.turn_completed", after=submitted)
        direct = first("core.brain.symphonia.turn.direct_answer")
        results = [e for e in related if e["kind"].startswith("voice.speech.") and e["data"].get("kind") == "result" and _t(e) >= started]
        queued = next((e for e in results if e["kind"] == "voice.speech.queued"), None)
        spoken = next((e for e in results if e["kind"] == "voice.speech.started"), None)
        done = next((e for e in results if e["kind"] == "voice.speech.completed"), None)
        interrupted = [e for e in results if e["kind"] == "voice.speech.interrupted"]
        dropped = [e for e in results if e["kind"] in {"voice.speech.abandoned", "voice.speech.expired", "voice.speech.superseded"}]
        closed = next((m for m in sorted(stopped.get(str(data.get("session_id") or ""), [])) if m >= started), None)
        progress = [e for e in related if e["kind"] == "core.brain.symphonia.progress.said"]
        turn_id = (dispatched or {}).get("data", {}).get("turn_id")
        run = None
        if turn_id and runs_root is not None and (runs_root / f"assistant-{turn_id}").is_dir():
            run = summarise_run(runs_root / f"assistant-{turn_id}")
        record = {
            "correlation_id": cid, "delegation_id": data.get("delegation_id"), "session_id": data.get("session_id"),
            "offered": offered, "submitted": event, "dispatched": dispatched, "completed": completed, "direct": direct,
            "queued": queued, "spoken": spoken, "done": done, "interrupted": interrupted, "dropped": dropped, "closed": closed,
            "progress": progress, "turn_id": turn_id, "run": run, "bench": request_rows.get(cid, {}),
            "request_text": data.get("request_text"), "request_chars": data.get("request_chars"),
            "answer_text": (direct or {}).get("data", {}).get("answer_text"),
            "answer_chars": (completed or {}).get("data", {}).get("answer_chars"),
        }
        if not record["answer_text"] and run and run.get("final_answer"):
            record["answer_text"] = run["final_answer"]
            record["answer_text_source"] = "symphonia final_answer.md"
        out.append(record)
    return out


# --------------------------------------------------------------------------- orb timeline


def conversation_end(events: list[dict[str, Any]]) -> datetime | None:
    """End of what the review is about: the last Live session stop (the rest of the window is idle sleep), else the last event."""

    stops = [_t(e) for e in _kind(events, "live.lifecycle.stopped")]
    return max(stops) + timedelta(seconds=5) if stops else (_t(events[-1]) if events else None)


def condense_orb(intervals: list[dict[str, Any]], min_s: float = 1.0) -> tuple[list[dict[str, Any]], int]:
    """Absorb blips shorter than `min_s` into the previous interval, then merge equal neighbours. Returns (rows, blips)."""

    blips = sum(1 for i in intervals if i["duration_s"] < min_s)
    kept: list[dict[str, Any]] = []
    for interval in intervals:
        if kept and interval["duration_s"] < min_s:
            kept[-1] = {**kept[-1], "end": interval["end"], "duration_s": round(kept[-1]["duration_s"] + interval["duration_s"], 2)}
        else:
            kept.append(dict(interval))
    merged: list[dict[str, Any]] = []
    for interval in kept:
        if merged and merged[-1]["displayed"] == interval["displayed"]:
            merged[-1]["end"] = interval["end"]
            merged[-1]["duration_s"] = round(merged[-1]["duration_s"] + interval["duration_s"], 2)
        else:
            merged.append(interval)
    return merged, blips


def orb_intervals(events: list[dict[str, Any]], window_end: datetime | None) -> list[dict[str, Any]]:
    rows = [e for e in _kind(events, "voice.visual") if window_end is None or _t(e) <= window_end]
    intervals: list[dict[str, Any]] = []
    for index, event in enumerate(rows):
        data = event["data"]
        until = _t(rows[index + 1]) if index + 1 < len(rows) else (window_end or (_t(events[-1]) if events else _t(event)))
        intervals.append({"start": _t(event), "end": until, "displayed": data.get("displayed"), "requested": data.get("requested"),
                          "brain_working": data.get("brain_working"), "brain_busy": data.get("brain_busy"),
                          "user_voice": data.get("user_voice"), "source": data.get("source"), "duration_s": round((until - _t(event)).total_seconds(), 2)})
    return intervals


def lifecycle_intervals(events: list[dict[str, Any]], window_end: datetime | None) -> list[dict[str, Any]]:
    rows = [e for e in _kind(events, "voice.lifecycle.state") if window_end is None or _t(e) <= window_end]
    out = []
    for index, event in enumerate(rows):
        until = _t(rows[index + 1]) if index + 1 < len(rows) else (window_end or _t(events[-1]))
        data = event["data"]
        out.append({"start": _t(event), "end": until, "state": data.get("state"), "code": data.get("code"), "preference": data.get("preference"),
                    "duration_s": round((until - _t(event)).total_seconds(), 2)})
    return out


def voice_busy_spans(events: list[dict[str, Any]], utterances: list[dict[str, Any]], timings: dict[int, dict[str, Any]]) -> list[tuple[datetime, datetime]]:
    """Spans where somebody is audibly active (voice speech, person speech), for the silent-thinking detector."""

    spans: list[tuple[datetime, datetime]] = []
    open_speech: dict[str, datetime] = {}
    for event in sorted(events, key=_t):
        sid = str(event["data"].get("speech_id") or "")
        if event["kind"] == "voice.speech.started":
            open_speech[sid] = _t(event)
        elif event["kind"] in {"voice.speech.completed", "voice.speech.interrupted", "voice.speech.abandoned", "voice.speech.expired"} and sid in open_speech:
            spans.append((open_speech.pop(sid), _t(event)))
    for event in _kind(events, "voice.live.exchange"):
        data = event["data"]
        if data.get("model_chars") and data.get("first_audio_ms") is not None:
            spans.append((timings[id(event)]["voice_at"], timings[id(event)]["voice_at"] + timedelta(seconds=min(float(data.get("model_chars") or 0) / 14.0, 120))))
    spans.extend((u["start"], u["end"]) for u in utterances)
    return spans


def _subtract(interval: tuple[datetime, datetime], spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    pieces = [interval]
    for start, end in sorted(spans):
        nxt: list[tuple[datetime, datetime]] = []
        for a, b in pieces:
            if end <= a or start >= b:
                nxt.append((a, b))
                continue
            if start > a:
                nxt.append((a, start))
            if end < b:
                nxt.append((end, b))
        pieces = nxt
    return pieces


# --------------------------------------------------------------------------- detectors


def _anomaly(code: str, title: str, severity: str, items: list[dict[str, Any]], hint: str) -> dict[str, Any]:
    return {"id": code, "title": title, "severity": severity, "count": len(items), "items": items, "hint": hint}


def _item(moment: datetime | None, text: str, **evidence: Any) -> dict[str, Any]:
    return {"t": _iso(moment), "text": text, **{k: v for k, v in evidence.items() if v is not None}}


def detect(events: list[dict[str, Any]], report: dict[str, Any], delegations: list[dict[str, Any]], utterances: list[dict[str, Any]],
           orb: list[dict[str, Any]], lifecycle: list[dict[str, Any]], speech_runs: list[dict[str, Any]], timings: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    exchanges = sorted(_kind(events, "voice.live.exchange"), key=_t)
    session_stops = sorted(_t(e) for e in _kind(events, "live.lifecycle.stopped"))
    converse = is_converse_only(events)

    # D1 - answer produced but never said (and why) / said then cut -------------------------------------------------
    # S12: the voice no longer delegates; D1 / D2 / D13 / D14 / D16 describe the delegation world and are retired for such a session
    # (their evidence is the delegation trace, which no longer exists): D17 / D18 replace them.
    d1, d1b = [], []
    for d in ([] if converse else delegations):
        produced = d["completed"] or d["direct"]
        if produced is None:
            reason = "session closed before the PA answered" if d["closed"] else "PA turn never completed in the window"
            d1.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: no PA answer ({reason})", correlation=d["correlation_id"]))
            continue
        if d["spoken"] is not None:
            cut = [e for e in d["interrupted"] if _t(e) >= _t(d["spoken"])]
            if cut and d["done"] is None:
                played = cut[-1]["data"].get("played_ms")
                d1b.append(_item(_t(cut[-1]), f"{d['delegation_id']}: answer started then interrupted after {played} ms of audio, never completed",
                                 answer_chars=d["answer_chars"], correlation=d["correlation_id"]))
            continue
        if d["dropped"]:
            last = d["dropped"][-1]
            why = f"{last['kind'].split('.')[-1]} ({last['data'].get('reason') or last['data'].get('status')})"
        elif d["closed"] and _t(produced) >= d["closed"]:
            why = "session closed before the answer was ready"
        elif d["queued"] is None:
            why = "never queued in the speech scheduler (held or dropped upstream of Voice)"
        else:
            why = "queued but never started"
        d1.append(_item(_t(produced), f"{d['delegation_id']}: PA answer ({d['answer_chars']} chars) produced, never said - {why}",
                        answer=_cut(d["answer_text"], 200) if d["answer_text"] else None, correlation=d["correlation_id"]))
    if not converse:
        found.append(_anomaly("D1", "PA answer produced but never said", "high", d1 + d1b,
                              "The answer reached Jarvis (`turn_completed` / `turn.direct_answer`) but no `voice.speech.started kind=result` completed for it. "
                              "Reason from `voice.speech.abandoned|expired|superseded`, the session stop, or the absence of any `voice.speech.queued`."))

    # D2 - substantial person speech with no delegation and no substantive voice answer -----------------------------
    offered_times = sorted(_t(d["offered"] or d["submitted"]) for d in delegations)
    d2 = []
    for u in ([] if converse else utterances):
        if u["chars"] < SUBSTANTIAL_PERSON_CHARS:
            continue
        window_end = u["end"] + timedelta(seconds=ANSWER_WINDOW_S)
        delegated = any(u["start"] - timedelta(seconds=2) <= m <= window_end for m in offered_times)
        answered = any(
            u["start"] <= timings[id(x)]["voice_at"] <= window_end and len(str(x["data"].get("model_text") or "")) >= SUBSTANTIVE_VOICE_CHARS for x in exchanges
        ) or any(
            e["kind"] == "voice.speech.started" and e["data"].get("kind") == "result" and u["end"] <= _t(e) <= window_end for e in events
        )
        if not delegated and not answered:
            d2.append(_item(u["start"], f"{u['chars']} chars said, nothing delegated and no substantive answer within {int(ANSWER_WINDOW_S)} s",
                            said=_cut(u["text"], 220)))
    if not converse:
        found.append(_anomaly("D2", "Substantial person speech with no delegation and no substantive voice answer", "high", d2,
                              f"Person utterance >= {SUBSTANTIAL_PERSON_CHARS} chars (reassembled across fragments) followed, within {int(ANSWER_WINDOW_S)} s, by neither a "
                              f"`voice.live.delegation offered` nor a voice answer >= {SUBSTANTIVE_VOICE_CHARS} chars nor a result speech."))

    # D3 - choppy turn-taking ------------------------------------------------------------------------------------------
    d3: list[dict[str, Any]] = []
    cluster: list[dict[str, Any]] = []

    def close_cluster() -> None:
        if len(cluster) >= CHOPPY_MIN_CLUSTER:
            first_, last_ = cluster[0], cluster[-1]
            span = _secs(_t(last_), _t(first_))
            d3.append(_item(_t(first_), f"{len(cluster)} short person fragments answered one by one within {span:.1f} s",
                            fragments=[_cut(str(c["data"].get("user_text")), 30) for c in cluster][:10],
                            voice=[_cut(str(c["data"].get("model_text")), 30) for c in cluster][:10]))
        cluster.clear()

    for event in exchanges:
        data = event["data"]
        fragment = (data.get("close_reason") == "user_spoke_again" and 0 < len(str(data.get("user_text") or "")) <= CHOPPY_FRAGMENT_CHARS
                    and bool(data.get("model_text")))
        if fragment and (not cluster or _secs(_t(event), _t(cluster[-1])) <= CHOPPY_GAP_S):
            cluster.append(event)
        else:
            close_cluster()
            if fragment:
                cluster.append(event)
    close_cluster()
    turns = _kind(events, "voice.live.user_turn")
    rapid = [e for e in turns if (e["data"].get("model_audio_age_ms_at_start") is not None and e["data"]["model_audio_age_ms_at_start"] < 800)]
    for event in rapid:
        d3.append(_item(_t(event), f"person started speaking {event['data']['model_audio_age_ms_at_start']} ms after the voice's last audio (talking over)",
                        said=_cut(event["data"].get("text"), 120)))
    gaps = [e for e in turns if e["data"].get("since_previous_turn_ms") is not None and e["data"]["since_previous_turn_ms"] < 1500]
    if len(gaps) >= CHOPPY_MIN_CLUSTER:
        d3.append(_item(_t(gaps[0]), f"{len(gaps)} person turns flushed < 1.5 s after the previous one (fragmented turns from the provider)"))
    found.append(_anomaly("D3", "Voice speaking while the person is still talking / fragments close together (choppy turn-taking)", "high", d3,
                          f"Clusters of >= {CHOPPY_MIN_CLUSTER} person fragments (<= {CHOPPY_FRAGMENT_CHARS} chars) each answered by the voice within {CHOPPY_GAP_S:.0f} s of "
                          "the previous one (`exchange.close_reason=user_spoke_again`); with S9 logs, turns that start within 800 ms of voice audio."))

    # D4 - unexpected sleep / lifecycle flip during the conversation -----------------------------------------------------
    d4 = []
    stops = session_stops[0] if session_stops else None
    for index, step in enumerate(lifecycle):
        if index == 0:
            continue
        previous = lifecycle[index - 1]
        during = stops is None or step["start"] <= stops
        if not during:
            continue
        if (previous["state"], step["state"]) == ("starting", "active"):
            continue
        d4.append(_item(step["start"], f"{previous['state']} -> {step['state']}" + (f" ({step['code']})" if step.get("code") else "")
                        + f" after {previous['duration_s']:.1f} s", preference=step.get("preference")))
    found.append(_anomaly("D4", "Unexpected sleep or lifecycle flip during the conversation", "medium", d4,
                          "`voice.lifecycle.state` changes while the Live session is open, other than the first starting->active. "
                          "A flip to `sleep` just after `active` means the conversation was put to sleep or restarted underneath the person."))

    # D5 - long silence after the person spoke ---------------------------------------------------------------------------
    d5 = []
    for event in _kind(events, "voice.live.turn_first_audio"):
        ms = event["data"].get("speech_end_to_first_audio_ms")
        if isinstance(ms, (int, float)) and ms / 1000.0 >= SILENCE_FIRST_SOUND_S:
            d5.append(_item(_t(event), f"{ms / 1000:.1f} s from the end of the person's turn to the voice's first audio ({event['data'].get('kind')})"))
    for d in delegations:
        ack = d["bench"].get("ack_first_audio_s")
        if ack is not None and ack >= SILENCE_FIRST_SOUND_S:
            d5.append(_item(_t(d["offered"] or d["submitted"]), f"{d['delegation_id']}: {ack:.1f} s from delegation to the voice's first audio"))
        gap = d["bench"].get("pa_done_to_spoken_s")
        if gap is not None and gap >= SILENCE_PA_TO_SPOKEN_S:
            d5.append(_item(_t(d["completed"]) if d["completed"] else None, f"{d['delegation_id']}: PA done -> answer said took {gap:.1f} s"))
    for event in _kind(events, "voice.live.turn_no_response"):
        d5.append(_item(_t(event), f"person's turn got no output ({event['data'].get('reason')}, waited {event['data'].get('waited_ms')} ms)"))
    found.append(_anomaly("D5", "Long silence after the person spoke", "medium", sorted(d5, key=lambda i: i.get("t") or ""),
                          f"End of turn to first audio >= {SILENCE_FIRST_SOUND_S:.0f} s, delegation to first audio >= {SILENCE_FIRST_SOUND_S:.0f} s, PA done to said >= "
                          f"{SILENCE_PA_TO_SPOKEN_S:.0f} s, or `voice.live.turn_no_response`."))

    # D6 - orb thinking while the voice is idle and only the PA works -----------------------------------------------------
    busy = voice_busy_spans(events, utterances, timings)
    d6 = []
    for interval in orb:
        if interval["displayed"] != "thinking":
            continue
        for a, b in _subtract((interval["start"], interval["end"]), busy):
            if (b - a).total_seconds() >= ORB_SILENT_THINKING_MIN_S:
                d6.append(_item(a, f"orb thinking for {(b - a).total_seconds():.1f} s while neither voice nor person was audible",
                                brain_working=interval["brain_working"], brain_busy=interval["brain_busy"], source=interval.get("source")))
    found.append(_anomaly("D6", "Orb thinking while the voice is idle (only the PA works)", "low", d6,
                          f"`voice.visual displayed=thinking` stretches >= {ORB_SILENT_THINKING_MIN_S:.0f} s outside every audible span (voice speech, person speech). "
                          "Since S8 the orb returns to `waiting` after 3 s of PA-only work, so anything above is a stuck colour (older traces: expected, but it is what the person sees as 'nothing is happening')."))

    # D7 - contentless acknowledgements ------------------------------------------------------------------------------------
    d7 = []
    for row in report["requests"]:
        if row["empty_acks"] > 1:
            d7.append(_item(_parse(row["offered_at"]), f"{row['empty_acks']} empty acks for one request (limit 1)", detail=row["empty_ack_detail"],
                            texts=row["backchannel_texts"][:5] or None))
    for event in exchanges:
        data = event["data"]
        model, person = str(data.get("model_text") or ""), str(data.get("user_text") or "")
        if data.get("kind") == "reflex" and model and bench.is_acknowledgement(model) and len(person) >= 30:
            d7.append(_item(_t(event), f"voice answered {len(person)} chars of speech with only '{_cut(model, 30)}'", said=_cut(person, 120)))
    for event in _kind(events, "voice.speech.started"):
        if event["data"].get("kind") == "ack":
            d7.append(_item(_t(event), "speech kind=ack started (scheduler acknowledgement)", correlation=event["data"].get("correlation_id")))
    found.append(_anomaly("D7", "Contentless acknowledgements", "medium", sorted(d7, key=lambda i: i.get("t") or ""),
                          "More than one empty ack per request (voice ack <= 60 chars, `speech kind=ack`, hollow progress relays), reflex answers that are a bare 'Oui' / "
                          "'D'accord' to real speech."))

    # D8 - truncations -----------------------------------------------------------------------------------------------------------
    d8 = [_item(_t(e), f"append truncated on channel {e['data'].get('channel')}: {e['data'].get('chunks')}/{e['data'].get('segments')} segments sent, "
                       f"{e['data'].get('dropped_bytes')} bytes dropped", speech_id=e["data"].get("speech_id"), delegation=e["data"].get("delegation_id"))
          for e in _kind(events, "voice.live.speech_truncated")]
    found.append(_anomaly("D8", "Truncated appends (voice.live.speech_truncated)", "medium", d8,
                          "Text handed to GPT-Live was cut at the provider's append bound: the tail was never given to the voice."))

    # D9 - errors / warnings -------------------------------------------------------------------------------------------------------
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        if str(event.get("level") or "").lower() in {"warning", "warn", "error", "critical"}:
            grouped[event["kind"]].append(event)
    d9 = []
    for kind, rows in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
        d9.append(_item(_t(rows[0]), f"{kind} x{len(rows)} (last {_hms(_t(rows[-1]))}): {_cut(rows[0].get('message'), 100)}", level=rows[0].get("level"),
                        reasons=sorted({str(r['data'].get('reason') or r['data'].get('code') or '') for r in rows} - {''}) or None))
    found.append(_anomaly("D9", "Errors and warnings in the trace", "medium", d9, "Every `level` warning/error event of the window, grouped by kind."))

    # D10 - missing expected events ----------------------------------------------------------------------------------------------------
    d10 = []
    first_audio_times = [_t(e) for e in _kind(events, "voice.live.turn_first_audio")]
    audible = [e for e in exchanges if e["data"].get("user_text") and e["data"].get("model_text") and e["data"].get("first_audio_ms") is not None
               and e["data"].get("kind") in {"reflex", "delegated"}]
    if audible and not first_audio_times:
        d10.append(_item(_t(audible[0]), f"no `voice.live.turn_first_audio` at all although {len(audible)} exchanges had voice audio: the running build predates Slice 04, "
                                          "so the 'first word < 1.5 s' target cannot be measured"))
    else:
        for event in audible:
            at = timings[id(event)]["voice_at"]
            if not any(at - timedelta(seconds=3) <= m <= at + timedelta(seconds=3) for m in first_audio_times):
                d10.append(_item(_t(event), f"exchange {event['data'].get('kind')} with audio but no `voice.live.turn_first_audio`", said=_cut(event["data"].get("user_text"), 80)))
    for d in delegations:
        missing = [name for name, value in (("turn_dispatched", d["dispatched"]), ("turn_completed", d["completed"] or d["closed"]),
                                            ("turn.direct_answer/speech", d["direct"] or d["queued"] or d["closed"])) if value is None]
        if missing:
            d10.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: missing {', '.join(missing)}", correlation=d["correlation_id"]))
        if d["turn_id"] and d["run"] is None:
            d10.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: no Symphonia run journal found for turn {d['turn_id']} (assistant-<turn_id> directory)"))
    if not _kind(events, "voice.live.session_config"):
        d10.append(_item(None, "trace has no `voice.live.session_config`: it predates the Slice 09 logs, so the GPT-Live configuration actually sent is unknown"))
    if not turns:
        d10.append(_item(None, "trace has no `voice.live.user_turn`: the person's words are rebuilt from exchanges and request boundaries (approximate)"))
    found.append(_anomaly("D10", "Missing expected events", "medium", d10, "Events a healthy turn emits and that are absent: first-audio measure, PA stages, Symphonia run journal, S9 logs."))

    # D11 - PA turns --------------------------------------------------------------------------------------------------------------------------
    d11 = []
    for d in delegations:
        row = d["bench"]
        if row.get("pa_dispatch_s") is not None and row["pa_dispatch_s"] >= PA_DISPATCH_SLOW_S:
            d11.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: {row['pa_dispatch_s']:.1f} s from submission to the PA receiving the turn"))
        if row.get("pa_turn_s") is not None and row["pa_turn_s"] >= PA_TURN_SLOW_S:
            d11.append(_item(_t(d["completed"]) if d["completed"] else None, f"{d['delegation_id']}: PA turn took {row['pa_turn_s']:.1f} s"))
        run = d["run"] or {}
        for retry in run.get("invalid_output_retries") or []:
            d11.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: PA output rejected ({retry['reason_code']}) at step {retry['step']}: the pass was paid twice"))
        if run.get("total_s") and run.get("sum_wall_ms") and run["total_s"] * 1000 - run["sum_wall_ms"] > 4000:
            d11.append(_item(_t(d["submitted"]), f"{d['delegation_id']}: {run['total_s'] * 1000 - run['sum_wall_ms']:.0f} ms of the run are outside every provider pass"))
    found.append(_anomaly("D11", "Slow or wasteful PA turns", "medium", d11,
                          f"Submission -> dispatch >= {PA_DISPATCH_SLOW_S:.0f} s, turn >= {PA_TURN_SLOW_S:.0f} s, output rejected and retried, run time outside the provider passes."))

    # D12 - speech cut before being heard ----------------------------------------------------------------------------------------------------------
    d12 = []
    for event in _kind(events, "voice.speech.interrupted"):
        played = event["data"].get("played_ms")
        if played is not None and played < 300:
            d12.append(_item(_t(event), f"speech {event['data'].get('kind')} interrupted after {played} ms ({event['data'].get('status')})",
                             work=event["data"].get("work_id"), correlation=event["data"].get("correlation_id")))
    found.append(_anomaly("D12", "Speech interrupted before it was heard", "medium", d12,
                          "`voice.speech.interrupted` with < 300 ms played: a progress point or answer spent for nothing (barge-in right after it started)."))

    # D13 - person words possibly lost between speech and the delegated request ----------------------------------------------------------------------
    d13 = []
    for d in delegations:
        chars = d["request_chars"]
        started = _t(d["offered"] or d["submitted"])
        before = [u for u in utterances if u["start"] <= started and (started - u["end"]).total_seconds() <= 30]
        if chars is not None and before and before[-1]["chars"] > chars * 1.15 + 20:
            d13.append(_item(started, f"{d['delegation_id']}: request carried {chars} chars but the person had said {before[-1]['chars']} chars just before",
                             said_tail=_cut(before[-1]["text"][chars:], 160)))
    if not converse:
        found.append(_anomaly("D13", "Request shorter than what the person said", "high", d13,
                              "Reassembled person utterance (ending <= 30 s before the delegation) is > 15% longer than `request_chars` sent to the PA."))

    # D14 - delegated acknowledgements / promises without delegation --------------------------------------------------------------------------------------------------------------
    d14 = [_item(_parse(row["offered_at"]), f"delegated an acknowledgement: '{_cut(row['user_text'] or row['heard_before_delegation'], 80)}'")
           for row in report["requests"] if row["acknowledgement_delegated"]]
    if not converse:
        found.append(_anomaly("D14", "Delegated acknowledgements", "medium", d14,
                              "Request text that is only 'ouais' / 'allô' / 'ok' (F3)."))

    # D16 - safety nets fired (the voice had to be forced to delegate) -------------------------------------------------------------------------
    d16 = [_item(_t(e), f"long turn ({e['data'].get('chars')} chars) forwarded to the PA by Voice, GPT-Live never delegated it", request=_cut(e["data"].get("request"), 160))
           for e in _kind(events, "voice.live.long_turn_forwarded")]
    d16 += [_item(_t(e), f"voice promised work, delegated by Voice (promise guard)", promised=_cut(e["data"].get("promised"), 100)) for e in _kind(events, "voice.live.promise_guard")]
    if not converse:
        found.append(_anomaly("D16", "Safety nets fired: Voice forced a delegation GPT-Live did not make", "medium", d16,
                              "`voice.live.long_turn_forwarded` / `voice.live.delegation status=forced_by_long_turn|forced_by_promise`: the request reached the PA only thanks to the guard. "
                              "Each one is a prompt/behaviour miss of the voice, even if the person was served."))

    # D15 - Speech-brain runs (publications) ------------------------------------------------------------------------------------------------------------------------------------
    d15 = []
    for run in speech_runs:
        if run.get("status") not in (None, "completed") or run.get("invalid_output_retries"):
            d15.append(_item(_parse(run.get("start")), f"{run['run']}: status {run.get('status')}, retries {len(run.get('invalid_output_retries') or [])}"))
        if run.get("total_s") is not None and run["total_s"] >= 20:
            d15.append(_item(_parse(run.get("start")), f"{run['run']}: Speech run took {run['total_s']:.1f} s"))
    found.append(_anomaly("D15", "Speech-brain runs failed or slow", "low", d15, "`event-<agent>-<stamp>` Symphonia runs of the window with a non-completed status, a rejected output, or >= 20 s."))

    if converse:
        found.extend(detect_converse(events, utterances))
    return found


def is_converse_only(events: list[dict[str, Any]]) -> bool:
    """S12: the Live session declared no delegation (`voice.live.session_config delegation=none`) or traced an utterance."""

    return (any(e["data"].get("delegation") == "none" for e in _kind(events, "voice.live.session_config"))
            or bool(_kind(events, "voice.live.utterance_sent") or _kind(events, "voice.live.utterance_failed")
                    or _kind(events, "core.brain.symphonia.utterance.dropped")))


def detect_converse(events: list[dict[str, Any]], utterances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """D17 / D18 (S12): a person turn never handed to the brains, a Speech SPEAK never said."""

    sent = sorted(_kind(events, "voice.live.utterance_sent"), key=_t)
    failed = sorted(_kind(events, "voice.live.utterance_failed"), key=_t)
    d17: list[dict[str, Any]] = []
    for e in failed:
        d = e["data"]
        d17.append(_item(_t(e), f"{d.get('utterance_id')}: {d.get('chars')} chars NOT handed to Core after {d.get('attempts')} attempt(s) "
                                f"({d.get('exception_type')}, HTTP {d.get('http_status')}, {d.get('code')})", end_reason=d.get("end_reason")))
    for e in sorted(_kind(events, "core.brain.symphonia.utterance.dropped") + _kind(events, "core.brain.symphonia.utterance.refused"), key=_t):
        d = e["data"]
        d17.append(_item(_t(e), f"{d.get('utterance_id')}: LOST by Core's outbox ({e['kind'].rsplit('.', 1)[-1]}: {d.get('reason') or d.get('code')}, "
                                f"{d.get('chars')} chars, HTTP {d.get('status')})"))
    for e in sent:
        d = e["data"]
        if (d.get("cut_to_accepted_ms") or 0) >= UTTERANCE_SLOW_MS or (d.get("attempts") or 1) > 1:
            d17.append(_item(_t(e), f"{d.get('utterance_id')}: handed over slowly ({d.get('cut_to_accepted_ms')} ms from the cut, {d.get('attempts')} attempt(s))",
                             end_reason=d.get("end_reason")))
    if sent or failed:
        # Person turns with no utterance trace: only judged when the session sent utterances at all (older traces have none).
        marks = [_t(e) for e in sent + failed]
        for u in utterances:
            if u["chars"] < 3:
                continue
            window_end = u["end"] + timedelta(seconds=UTTERANCE_SENT_WITHIN_S)
            if not any(u["start"] - timedelta(seconds=1) <= m <= window_end for m in marks):
                d17.append(_item(u["start"], f"{u['chars']} chars said, no `voice.live.utterance_sent` within {int(UTTERANCE_SENT_WITHIN_S)} s", said=_cut(u["text"], 200)))
    found = [_anomaly("D17", "Person turn never handed to the brains (or slowly)", "high", d17,
                      "`voice.live.utterance_failed`; `utterance_sent` with `cut_to_accepted_ms` >= 3 s or more than one attempt; a person turn with no "
                      f"`utterance_sent` within {int(UTTERANCE_SENT_WITHIN_S)} s of its end. Symphonia's own `core.brain.symphonia.utterance.*` events (queued / retry / refused / dropped) say where it was lost.")]
    said_ids: dict[str, datetime] = {}
    for e in events:
        if e["kind"] in {"voice.speech.started", "voice.speech.completed"}:
            work = str(e["data"].get("work_id") or "")
            if work.startswith("speech_publication:"):
                said_ids.setdefault(work.rsplit(":", 1)[-1], _t(e))
    end = max((_t(e) for e in events), default=None)
    d18: list[dict[str, Any]] = []
    for e in sorted(_kind(events, "core.brain.symphonia.speech.received"), key=_t):
        d = e["data"]
        if d.get("delivery") not in {"speak", "verbatim"} or d.get("outcome") not in {"queued", "revised"}:
            continue
        said = said_ids.get(str(d.get("announcement_id")))
        withdrawn = any(str(d.get("announcement_id")) in (x["data"].get("supersedes") or []) for x in _kind(events, "core.brain.symphonia.speech.received"))
        if said is None and not withdrawn and end is not None and (end - _t(e)).total_seconds() >= SPEAK_SAID_WITHIN_S:
            d18.append(_item(_t(e), f"Speech {d.get('delivery')} publication {d.get('announcement_id')} queued for the voice, never said within {int(SPEAK_SAID_WITHIN_S)} s"))
        elif said is not None and (said - _t(e)).total_seconds() >= SPEAK_SAID_WITHIN_S:
            d18.append(_item(_t(e), f"Speech {d.get('delivery')} publication {d.get('announcement_id')} said {int((said - _t(e)).total_seconds())} s after it was queued"))
    found.append(_anomaly("D18", "Speech SPEAK never said (or said very late)", "high", d18,
                          "`core.brain.symphonia.speech.received` (speak / verbatim, queued) with no `voice.speech.started` of the same `speech_publication:<delivery>:<announcement_id>`. "
                          "Since S12 nothing holds a publication for a PA turn: it is said as soon as the voice and the person are quiet."))
    # D19 - the voice talks over the person (S13) ---------------------------------------------------------------------------------------
    d19: list[dict[str, Any]] = []
    for e in sent:
        d = e["data"]
        if d.get("end_reason") == "voice_answered" and (d.get("quiet_ms") or 0) < FLOOR_HOLD_S * 1000:
            d19.append(_item(_t(e), f"the voice started answering {d.get('quiet_ms')} ms after the person's last word (< {int(FLOOR_HOLD_S * 1000)} ms): "
                                    f"turn cut `voice_answered`", utterance=d.get("utterance_id"), said=_cut(d.get("text"), 100)))
    held = _kind(events, "voice.live.floor_held")
    prevented = [e for e in held if e["data"].get("phase") == "start"]
    found.append(_anomaly("D19", "Voice talks over the person (starts within FLOOR_HOLD_S of a person word)", "high", d19,
                          f"`voice.live.utterance_sent` with `end_reason=voice_answered` and `quiet_ms` < {int(FLOOR_HOLD_S * 1000)}: GPT-Live started answering a pause of the person. "
                          f"Since S13 the floor guard drops those outputs (`voice.live.floor_held`, {len(prevented)} prevented in this window) and no `voice_answered` cut "
                          "should remain below the threshold."))
    # D21 - a reply generated but never heard (S16) ---------------------------------------------------------------------------------------
    d21 = [_item(_t(e), f"the voice generated {e['data'].get('model_chars')} chars that were never played ({e['kind'] if False else e['data'].get('kind')}, "
                        f"close `{e['data'].get('close_reason')}`)", said=_cut(e["data"].get("model_text"), 120))
           for e in sorted(_kind(events, "voice.live.exchange"), key=_t)
           if e["data"].get("heard") is False and (e["data"].get("model_chars") or 0) >= 10
           and e["data"].get("kind") in {"reflex", "relayed", "spontaneous"} and not e["data"].get("commentary_appends")]
    found.append(_anomaly("D21", "Reply generated, never heard", "high", d21,
                          "`voice.live.exchange` with model words and `heard: false` (S16: nothing of it was played, so nothing may be reported to Symphonia as said). "
                          "Typical cause: a barge-in latch dropping the reply to the next turn (17/12/2026 10:47-10:54)."))
    # D22 - bare filler as a whole turn (S16d) ---------------------------------------------------------------------------------------------
    answers = sorted([_t(e) for e in _kind(events, "voice.speech.started") if str(e["data"].get("work_id") or "").startswith("speech_publication:")]
                     + [_t(e) for e in _kind(events, "voice.live.exchange") if e["data"].get("kind") == "relayed"])
    d22: list[dict[str, Any]] = []
    previous: dict[str, tuple[datetime, str]] = {}
    for e in sorted(_kind(events, "voice.live.exchange"), key=_t):
        d = e["data"]
        model = str(d.get("model_text") or "").strip()
        before = previous.get(str(d.get("session_id")))
        previous[str(d.get("session_id"))] = (_t(e), model)
        if d.get("kind") != "reflex" or not model or len(model) > BARE_FILLER_MAX_CHARS or d.get("heard") is False or not str(d.get("user_text") or "").strip():
            continue
        # A fragment is not a turn: a lowercase start, or the tail of an answer cut a moment ago (the previous exchange did not end a sentence).
        if not model[0].isupper() or (before is not None and (_t(e) - before[0]).total_seconds() <= 3.0 and before[1] and before[1][-1] not in ".!?…"):
            continue
        moment = _t(e)
        if any(moment < answer <= moment + timedelta(seconds=BARE_FILLER_ANSWER_WITHIN_S) for answer in answers):
            continue
        d22.append(_item(moment, f"the voice answered « {model} » ({len(model)} chars) and nothing relayed followed within {int(BARE_FILLER_ANSWER_WITHIN_S)} s",
                         user=_cut(d.get("user_text"), 120)))
    found.append(_anomaly("D22", "Bare filler as a whole turn (« je regarde », « j'y pense » then silence)", "high", d22,
                          f"`voice.live.exchange` kind `reflex` of <= {BARE_FILLER_MAX_CHARS} chars on a real person turn, with no published Speech answer said and no relayed exchange "
                          f"within {int(BARE_FILLER_ANSWER_WITHIN_S)} s. Prompt v4.3 forbids it: the voice answers with its context or says plainly what it lacks."))
    # D23 - the same thing said twice in a session (S16d) --------------------------------------------------------------------------------
    def words(text: str) -> set[str]:
        return {w for w in re.findall(r"[a-zà-ÿ0-9']{4,}", _norm(text))}

    d23: list[dict[str, Any]] = []
    said_by_session: dict[str, list[tuple[datetime, str, set[str]]]] = defaultdict(list)
    for e in sorted(_kind(events, "voice.live.exchange"), key=_t):
        d = e["data"]
        text = str(d.get("model_text") or "")
        if len(text) >= REPEAT_MIN_CHARS and d.get("heard") is not False:
            said_by_session[str(d.get("session_id"))].append((_t(e), text, words(text)))
    for session, items in said_by_session.items():
        for index, (moment, text, bag) in enumerate(items):
            for earlier_moment, earlier_text, earlier_bag in items[:index]:
                union = bag | earlier_bag
                if union and len(bag & earlier_bag) / len(union) >= REPEAT_OVERLAP:
                    d23.append(_item(moment, f"repeats what was said at {_hms(earlier_moment)} ({len(bag & earlier_bag)} shared words)",
                                     session=session, said=_cut(text, 100), before=_cut(earlier_text, 100)))
                    break
    found.append(_anomaly("D23", "Same topic said twice in a session (repetition)", "high", d23,
                          f"Two heard voice answers of >= {REPEAT_MIN_CHARS} chars whose content words overlap >= {int(REPEAT_OVERLAP * 100)} %. Typical cause: stale context re-served "
                          "at each opening or a superseded / closed topic that stayed live."))
    # D24 - stale or heavy context at session open (S16d) ---------------------------------------------------------------------------------
    d24: list[dict[str, Any]] = []
    for e in sorted(_kind(events, "voice.initial_context.served"), key=_t):
        roles = [m.get("role") for m in e["data"].get("messages") or []]
        turns = [r for r in roles if r in {"user", "assistant"}]
        if turns:
            d24.append(_item(_t(e), f"initial context carries {len(turns)} heard turn(s) of the shared conversation (earlier sessions replayed)",
                             hash=e["data"].get("hash"), roles=roles))
    opens = sorted(_t(e) for e in _kind(events, "voice.live.session_config"))
    for moment in opens:
        flood = sum(int(e["data"].get("chars") or 0) for e in _kind(events, "core.brain.symphonia.speech.relayed")
                    if e["data"].get("delivery") == "quiet" and moment - timedelta(seconds=10) <= _t(e) <= moment + timedelta(seconds=10))
        if flood >= OPEN_FLOOD_CHARS:
            d24.append(_item(moment, f"{flood} chars of silent re-brief relayed around this opening (flood; stale items re-sent)"))
    found.append(_anomaly("D24", "Stale or heavy context served at session open", "high", d24,
                          "`voice.initial_context.served` messages of role user/assistant (earlier sessions replayed), or >= "
                          f"{OPEN_FLOOD_CHARS} chars of quiet re-brief within 10 s of a session start."))
    # D25 - observation fidelity: outputs reported only at session close (S16d) ----------------------------------------------------------
    d25: list[dict[str, Any]] = []
    stops = sorted(_t(e) for e in _kind(events, "live.lifecycle.stopped"))
    for e in _kind(events, "core.brain.symphonia.observation.posted"):
        if "voice_output" not in (e["data"].get("kinds") or []) or int(e["data"].get("count") or 0) < 2:
            continue
        if any(0 <= (_t(e) - stop).total_seconds() <= CLOSE_FLUSH_WINDOW_S for stop in stops):
            d25.append(_item(_t(e), f"{e['data'].get('count')} voice outputs reported to Speech only at session close (estimated flush)"))
    found.append(_anomaly("D25", "Voice outputs reported to Speech only at session close", "medium", d25,
                          "`observation.posted` with >= 2 `voice_output` within 3 s of a session stop: the full answers reached Symphonia late, so the ledger "
                          "kept said items open and said them again."))
    # D20 - progress said by the voice (S13: never) --------------------------------------------------------------------------------------
    d20 = [_item(_t(e), f"progress speech said: {e['data'].get('work_id')}") for e in sorted(_kind(events, "voice.speech.started"), key=_t)
           if str(e["data"].get("work_id") or "").startswith("speech_progress:")]
    found.append(_anomaly("D20", "Progress points said by the voice", "medium", d20,
                          "`voice.speech.started` on a `speech_progress:` work id. Since S13 progress is shown in the window only, never said."))
    return found


def _parse(value: Any) -> datetime | None:
    try:
        return bench.parse_ts(value) if value else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- scorecard


def _stats(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    if not ordered:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    return {"n": len(ordered), "p50": statistics.median(ordered),
            "p95": ordered[min(len(ordered) - 1, max(0, round(0.95 * (len(ordered) - 1))))], "max": ordered[-1]}


def request_to_first_content(events: list[dict[str, Any]]) -> dict[str, Any]:
    """S13: utterance end (the cut, `core.brain.symphonia.utterance.queued`) -> the first Speech SPEAK said after it.

    One value per person turn that was followed, within `SPEAK_SAID_WITHIN_S`, by a `voice.speech.started` of a published
    `speech_publication:` (progress and the acknowledgements of the voice itself are not content)."""

    said = sorted(_t(e) for e in _kind(events, "voice.speech.started") if str(e["data"].get("work_id") or "").startswith("speech_publication:"))
    cuts = sorted(_t(e) for e in _kind(events, "core.brain.symphonia.utterance.queued"))
    values: list[float] = []
    waiting: list[datetime] = []
    marks = sorted([(c, 0) for c in cuts] + [(m, 1) for m in said])
    for moment, is_speak in marks:
        if not is_speak:
            waiting.append(moment)
        elif waiting:
            # One Speech SPEAK answers every person turn that was waiting: the request is the OLDEST of them.
            if (moment - waiting[0]).total_seconds() <= SPEAK_SAID_WITHIN_S:
                values.append((moment - waiting[0]).total_seconds())
            waiting = []
    return _stats(values)


def scorecard(report: dict[str, Any], delegations: list[dict[str, Any]], utterances: list[dict[str, Any]], events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    summary = report["summary"]
    rows: list[dict[str, Any]] = []

    def row(name: str, target: str, measured: str, verdict: bool | None) -> None:
        rows.append({"criterion": name, "target": target, "measured": measured, "verdict": "PASS" if verdict else ("NO DATA" if verdict is None else "FAIL")})

    exchanges_with_speech = summary["exchanges_with_person_speech"]
    row("Real session of at least 10 exchanges", f">= {MIN_EXCHANGES} exchanges with person speech", str(exchanges_with_speech), exchanges_with_speech >= MIN_EXCHANGES)
    chit = summary["chit_chat_speech_end_to_first_audio_s"]
    sources = Counter(str(e["data"].get("end_source") or "unknown") for e in _kind(events or [], "voice.live.turn_first_audio"))
    row("Chit-chat first word", "< 1.5 s after end of speech, every turn",
        f"n={chit['n']}, p50={_f(chit['p50'])} s, p95={_f(chit['p95'])} s, max={_f(chit['max'])} s, {summary['chit_chat_over_target']} over; end of turn from {dict(sources)}" if chit["n"]
        else "no `voice.live.turn_first_audio kind=chit_chat` measured (indicative, exchange.first_audio_ms of all exchanges with speech: "
             f"n={summary['speech_end_to_first_audio_s']['n']}, p50={_f(summary['speech_end_to_first_audio_s']['p50'])} s, p95={_f(summary['speech_end_to_first_audio_s']['p95'])} s)",
        None if not chit["n"] else summary["chit_chat_over_target"] == 0)
    content = summary["first_content_s"]
    if events is not None and is_converse_only(events):
        content = request_to_first_content(events)
    row("Request -> first content p50", f"<= {FIRST_CONTENT_P50_S:.0f} s", f"{_f(content['p50'])} s over {content['n']} answered requests" if content["n"] else "no answered request",
        None if not content["n"] else content["p50"] <= FIRST_CONTENT_P50_S)
    row("Request -> first content p95", f"<= {FIRST_CONTENT_P95_S:.0f} s", f"{_f(content['p95'])} s (max {_f(content['max'])} s)" if content["n"] else "no answered request",
        None if not content["n"] else content["p95"] <= FIRST_CONTENT_P95_S)
    long_turns = [d for d in delegations if (d["bench"].get("pa_turn_s") or 0) > PROGRESS_REQUIRED_AFTER_S]
    without = [d for d in long_turns if not d["progress"]]
    row("Progress point when the turn exceeds 10 s", "every PA turn > 10 s has a real progress point",
        f"{len(long_turns) - len(without)}/{len(long_turns)} long turns had one", None if not long_turns else not without)
    row("Lost answers", "0 (an answer after close is said at reopening or kept in context)", f"{summary['answers_lost']} never said, {summary['answers_after_close']} after close",
        summary["answers_lost"] == 0 and summary["answers_after_close"] == 0 if summary["requests"] else None)
    row("Empty acks per request", "<= 1", f"{summary['empty_acks_per_request']} per request, {summary['requests_with_more_than_one_empty_ack']} requests with more than 1",
        summary["requests_with_more_than_one_empty_ack"] == 0 if summary["requests"] else None)
    row("Delegated acknowledgements", "0", str(summary["acknowledgements_delegated"]), summary["acknowledgements_delegated"] == 0)
    if events is not None and is_converse_only(events):
        over = [e for e in _kind(events, "voice.live.utterance_sent")
                if e["data"].get("end_reason") == "voice_answered" and (e["data"].get("quiet_ms") or 0) < FLOOR_HOLD_S * 1000]
        row("Voice never talks over the person", f"0 voice starts within {int(FLOOR_HOLD_S * 1000)} ms of a person word", str(len(over)),
            len(over) == 0 if _kind(events, "voice.live.utterance_sent") else None)
        said_progress = [e for e in _kind(events, "voice.speech.started") if str(e["data"].get("work_id") or "").startswith("speech_progress:")]
        row("Progress never said", "0", str(len(said_progress)), len(said_progress) == 0)
    return rows


# --------------------------------------------------------------------------- transcript


def _group_speech_brain(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Speech publications that arrive in a burst (the quiet context at launch) become one row."""

    out: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: r["t"]):
        last = out[-1] if out else None
        if row["lane"] == "SPEECH-BRAIN" and last is not None and last["lane"] == "SPEECH-BRAIN" and last.get("mode") == row.get("mode") \
                and (row["t"] - last["last_t"]).total_seconds() <= 2.0:
            last["n"] += 1
            last["last_t"] = row["t"]
            continue
        if row["lane"] == "SPEECH-BRAIN":
            row = {**row, "n": 1, "last_t": row["t"]}
        out.append(row)
    for row in out:
        if row["lane"] == "SPEECH-BRAIN" and row["n"] > 1:
            row["text"] += f" (x{row['n']} within {(row['last_t'] - row['t']).total_seconds():.1f} s)"
    return out


LANES = ["SESSION", "STATE", "PERSON", "UTTERANCE", "BARGE-IN", "VOICE", "DELEGATE", "PROGRESS", "PA ANSWER"]


def transcript_rows(events: list[dict[str, Any]], delegations: list[dict[str, Any]], utterances: list[dict[str, Any]], source: str,
                    timings: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(moment: datetime, lane: str, text: str, **extra: Any) -> None:
        rows.append({"t": moment, "lane": lane, "text": text, **extra})

    for u in utterances:
        add(u["start"], "PERSON", u["text"] or "(speech without transcript)", chars=u["chars"], fragments=u["n"], approx=source != "user_turn")
    for event in sorted(_kind(events, "voice.live.exchange"), key=_t):
        data = event["data"]
        text = str(data.get("model_text") or "")
        if not text:
            continue
        add(timings[id(event)]["voice_at"], "VOICE", text, kind=data.get("kind"), close=data.get("close_reason"), first_audio_ms=data.get("first_audio_ms"), chars=data.get("model_chars"))
    for d in delegations:
        offered = d["offered"] or d["submitted"]
        request = d["request_text"] or next((u["text"] for u in reversed(utterances) if u["start"] <= _t(offered)), None)
        add(_t(offered), "DELEGATE", f"request to the PA ({d['request_chars']} chars): {request or '(text not logged)'}",
            delegation=d["delegation_id"], text_source="request_text" if d["request_text"] else "reassembled speech (approx.)")
        for p in d["progress"]:
            add(_t(p), "PROGRESS", f"real progress point said by Core ({p['data'].get('chars')} chars)" + (f": {p['data']['text']}" if p["data"].get("text") else ""), delegation=d["delegation_id"])
        end = d["completed"] or d["direct"]
        if end is not None:
            took = _secs(_t(end), _t(d["dispatched"]) if d["dispatched"] else None)
            run = d["run"] or {}
            suffix = f", model {run.get('model')}, effort {(run.get('reasoning') or {}).get('effective')}" if run else ""
            add(_t(end), "PA ANSWER", f"({d['answer_chars']} chars, PA turn {_f(took)} s{suffix}): {d['answer_text'] or '(text not logged)'}", delegation=d["delegation_id"])
    for event in sorted(events, key=_t):
        data, kind = event["data"], event["kind"]
        if kind == "voice.speech.started":
            add(_t(event), "SPEECH", f"{data.get('kind')} speech started ({_cut(data.get('work_id'), 50)})")
        elif kind == "voice.speech.completed":
            add(_t(event), "SPEECH", f"{data.get('kind')} speech completed ({_cut(data.get('work_id'), 50)})")
        elif kind == "voice.speech.interrupted":
            add(_t(event), "SPEECH", f"{data.get('kind')} speech INTERRUPTED, {data.get('status')}, played {data.get('played_ms')} ms ({_cut(data.get('work_id'), 50)})")
        elif kind in {"voice.speech.abandoned", "voice.speech.expired", "voice.speech.superseded"}:
            add(_t(event), "SPEECH", f"{data.get('kind')} speech {kind.split('.')[-1].upper()} reason={data.get('reason')}" + (f": {_cut(data.get('text'), 200)}" if data.get("text") else ""))
        elif kind == "core.brain.symphonia.speech.received":
            add(_t(event), "SPEECH-BRAIN", f"Speech publication {data.get('mode')} delivery={data.get('delivery')} outcome={data.get('outcome')}"
                                           + (f" supersedes={len(data.get('supersedes') or [])}" if data.get("supersedes") else ""), mode=data.get("mode"))
        elif kind == "voice.barge_in":
            add(_t(event), "BARGE-IN", f"person cut the voice after {data.get('played_ms')} ms (stop latency {data.get('stop_latency_ms')} ms, {data.get('reason')})")
        elif kind == "voice.barge_in_rejected":
            add(_t(event), "BARGE-IN", f"speech too brief to interrupt, voice resumes ({data.get('code')})")
        elif kind == "voice.live.speech_truncated":
            add(_t(event), "TRUNCATION", f"append on {data.get('channel')} cut: {data.get('dropped_bytes')} bytes dropped ({data.get('chunks')}/{data.get('segments')} segments)")
        elif kind == "voice.live.turn_no_response":
            add(_t(event), "NO-RESPONSE", f"voice gave nothing after the person's turn ({data.get('reason')}, {data.get('waited_ms')} ms)")
        elif kind == "voice.live.utterance_sent":
            add(_t(event), "UTTERANCE", f"person turn handed to Core for both brains ({data.get('chars')} chars, {data.get('end_reason')}, quiet {data.get('quiet_ms')} ms, "
                                        f"send {data.get('send_ms')} ms, {data.get('attempts')} attempt(s)): {_cut(data.get('text'), 200)}", utterance=data.get("utterance_id"))
        elif kind == "voice.live.utterance_failed":
            add(_t(event), "UTTERANCE", f"person turn NOT handed to Core ({data.get('chars')} chars, {data.get('exception_type')}, HTTP {data.get('http_status')})", utterance=data.get("utterance_id"))
        elif kind == "voice.live.promise_guard":
            add(_t(event), "GUARD", f"voice promised work without delegating; delegated by Voice: {_cut(data.get('promised'), 100)}")
        elif kind in {"live.lifecycle.bound", "live.lifecycle.stopped"}:
            add(_t(event), "SESSION", f"Live session {kind.rsplit('.', 1)[-1]} ({_cut(data.get('session_id'), 8)})")
        elif kind == "voice.lifecycle.state":
            add(_t(event), "STATE", f"voice lifecycle -> {data.get('state')}" + (f" ({data.get('code')})" if data.get("code") else ""))
        elif kind == "voice.live.session_config":
            add(_t(event), "SESSION", f"GPT-Live session config: model {data.get('model')}, voice {data.get('voice')}, turn detection {data.get('turn_detection')}, instructions {data.get('instructions_chars')} chars")
    rows = _group_speech_brain(rows)
    rows.sort(key=lambda r: (r["t"], LANES.index(r["lane"]) if r["lane"] in LANES else 9))
    return rows


# --------------------------------------------------------------------------- assembly


def review(events: list[dict[str, Any]], *, window: str, window_end: datetime | None, symphonia: Path | None, begin: datetime | None) -> dict[str, Any]:
    runs_root = None
    if symphonia is not None and (symphonia / "local_project" / "artifacts" / "agent-runs").is_dir():
        runs_root = symphonia / "local_project" / "artifacts" / "agent-runs"
    report = bench.build_report(events)
    delegations = build_delegations(events, report, runs_root)
    timings = exchange_timings(events)
    utterances, source = person_utterances(events, timings)
    end_of_talk = conversation_end(events)
    orb = orb_intervals(events, end_of_talk)
    lifecycle = lifecycle_intervals(events, end_of_talk)
    speech_runs = [summarise_run(p) for p in list_event_runs(runs_root, begin, window_end)] if runs_root is not None else []
    lane_runs = list_utterance_runs(runs_root, begin, window_end) if runs_root is not None else []
    utterance_lane = join_utterance_lane(events, lane_runs)
    anomalies = detect(events, report, delegations, utterances, orb, lifecycle, speech_runs, timings)
    server = server_log_problems(symphonia, begin, window_end) if symphonia is not None else None
    return {
        "window": window, "events": len(events), "person_words_source": source, "report": report,
        "transcript": transcript_rows(events, delegations, utterances, source, timings), "utterances": utterances,
        "orb": orb, "lifecycle": lifecycle, "delegations": delegations, "speech_runs": speech_runs, "utterance_lane": utterance_lane,
        "anomalies": anomalies, "scorecard": scorecard(report, delegations, utterances, events), "server_log": server,
        "symphonia": {"root": str(symphonia) if symphonia else None, "runs_root": str(runs_root) if runs_root else None},
        "trace_features": {"user_turn": bool(_kind(events, "voice.live.user_turn")), "session_config": bool(_kind(events, "voice.live.session_config")),
                           "turn_first_audio": bool(_kind(events, "voice.live.turn_first_audio")),
                           "request_text": any(d["request_text"] for d in delegations), "answer_text": any(d["direct"] and d["direct"]["data"].get("answer_text") for d in delegations)},
    }


# --------------------------------------------------------------------------- rendering


def _bar(rows: list[dict[str, Any]]) -> str:
    return "\n".join(rows)


def render_markdown(result: dict[str, Any]) -> str:
    out: list[str] = [f"# Maestro session review ({result['window']})", ""]
    features = result["trace_features"]
    out += [f"- Trace events in window: {result['events']}; all times UTC. Person words source: **{result['person_words_source']}**"
            + ("" if features["user_turn"] else " (this trace predates the S9 `voice.live.user_turn` log: words rebuilt from request boundaries and exchanges, approximate)") + ".",
            f"- Symphonia run journals: {result['symphonia']['runs_root'] or 'not available'}.", ""]

    out += ["## 1. Scorecard vs Task acceptance", "", "| Criterion | Target | Measured | Verdict |", "|---|---|---|---|"]
    out += [f"| {r['criterion']} | {r['target']} | {_cell(r['measured'], 120)} | **{r['verdict']}** |" for r in result["scorecard"]]
    fails = [r["criterion"] for r in result["scorecard"] if r["verdict"] == "FAIL"]
    out += ["", f"Failing: {', '.join(fails) if fails else 'none'}.", ""]

    out += ["## 2. Anomalies", "", "| Id | Detector | Severity | Count |", "|---|---|---|---|"]
    out += [f"| {a['id']} | {a['title']} | {a['severity']} | **{a['count']}** |" for a in result["anomalies"]]
    out.append("")
    for a in result["anomalies"]:
        if not a["items"]:
            continue
        out += [f"### {a['id']} - {a['title']} ({a['count']})", "", f"_{a['hint']}_", ""]
        for item in a["items"][:FRAGMENT_CAP]:
            extras = {k: v for k, v in item.items() if k not in {"t", "text"}}
            tail = "  " + json.dumps(extras, ensure_ascii=False) if extras else ""
            out.append(f"- `{(item.get('t') or '-')[11:23]}` {item['text']}{tail}")
        if a["count"] > FRAGMENT_CAP:
            out.append(f"- ... {a['count'] - FRAGMENT_CAP} more (use --json for all)")
        out.append("")

    out += ["## 3. Conversation transcript", "",
            "Person words are the reassembled utterance (all fragments), the voice line is what GPT-Live said (transcript), `DELEGATE` the request sent to the PA, "
            "`PA ANSWER` the PA's reply. `~` marks person text rebuilt from older logs.", "", "| Time (UTC) | Lane | Text |", "|---|---|---|"]
    for r in result["transcript"]:
        lane = r["lane"]
        mark = "~" if r.get("approx") else ""
        meta = ""
        if lane == "PERSON":
            meta = f" _({r['chars']} chars, {r['fragments']} fragment{'s' if r['fragments'] != 1 else ''})_"
        elif lane == "VOICE":
            meta = f" _({r.get('kind')}, first audio {r.get('first_audio_ms')} ms)_" if r.get("first_audio_ms") is not None else f" _({r.get('kind')})_"
        size = 4000 if lane in {"PERSON", "DELEGATE", "PA ANSWER"} else 420
        out.append(f"| {_hms(r['t'])} | {lane} | {mark}{_cell(r['text'], size)}{meta} |")
    out.append("")

    out += ["## 4. Orb and voice state timeline", "", "### Orb (`voice.visual`, displayed colour)", "", "| From | To | Orb | Requested | brain working/busy | person voice | Set by |", "|---|---|---|---|---|---|---|"]
    merged, blips = condense_orb(result["orb"])
    out[-3:-3] = [f"{len(result['orb'])} raw colour changes, {blips} lasting under 1 s (absorbed below). Review ends at the last Live session stop.", ""]
    for interval in merged:
        out.append(f"| {_hms(interval['start'])} | {_hms(interval['end'])} ({interval['duration_s']:.1f} s) | {interval['displayed']} | {interval['requested']} | "
                   f"{interval['brain_working']}/{interval['brain_busy']} | {interval.get('user_voice')} | {_cell(interval.get('source') or '-', 50)} |")
    totals: Counter[str] = Counter()
    for interval in result["orb"]:
        totals[str(interval["displayed"])] += interval["duration_s"]
    out += ["", "Time per orb state: " + ", ".join(f"{k} {v:.0f} s" for k, v in totals.most_common()) + ".", "",
            "### Voice lifecycle (`voice.lifecycle.state`)", "", "| From | Duration | State | Code | Preference |", "|---|---|---|---|---|"]
    out += [f"| {_hms(i['start'])} | {i['duration_s']:.1f} s | {i['state']} | {i['code'] or '-'} | {i['preference']} |" for i in result["lifecycle"]]
    out.append("")

    out += ["## 5. PA turns (Jarvis trace joined with Symphonia run journals)", ""]
    lane = result.get("utterance_lane") or []
    if lane:
        out += ["### Utterance-lane PA turns (Symphonia Home runs of reason `conversation_turn`, joined to the person's utterances by time and id)", "",
                "| # | Run start (UTC) | Utterance end -> run | Run | Status | Passes | Model | Utterances handled |", "|---|---|---|---|---|---|---|---|"]
        for index, turn in enumerate(lane, 1):
            ids = ", ".join(i.rsplit(":", 1)[-1] for i in turn["utterance_ids"]) or "-"
            out.append(f"| {index} | {_hms(turn['start'])} | {_f(turn['cut_to_run_s']) + ' s' if turn['cut_to_run_s'] is not None else 'no utterance (event / wake)'} | {_f(turn['total_s'])} s | {turn['status'] or '-'} | {turn['passes'] or '-'} | "
                       f"{turn['model'] or '-'} | {len(turn['utterance_ids'])} (#{ids}) |")
        out.append("")
    out += [
            "| # | Delegated (UTC) | Submit->PA | Dispatch->run | Run | Run->done | PA turn | PA->said | Model | Effort | Passes | Tools (approx. ms) | Retries | Answer chars |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for index, d in enumerate(result["delegations"], 1):
        row, run = d["bench"], d["run"] or {}
        tools = ", ".join(f"{t['tool']} {t['approx_ms']}" + ("" if t["ok"] else " FAILED") for t in run.get("tool_calls", [])) or "-"
        passes = len(run.get("passes", [])) or "-"
        pre = _secs(_parse(run.get("start")), _t(d["dispatched"]) if d["dispatched"] else None)
        post = _secs(_t(d["completed"]) if d["completed"] else None, _parse(run.get("end")))
        out.append(f"| {index} | {_hms(_t(d['offered'] or d['submitted']))} | {_f(row.get('pa_dispatch_s'))} s | {_f(pre)} s | {_f(run.get('total_s'))} s | {_f(post)} s | "
                   f"{_f(row.get('pa_turn_s'))} s | {_f(row.get('pa_done_to_spoken_s'))} s | "
                   f"{run.get('model') or '-'} | {(run.get('reasoning') or {}).get('effective') or '-'} | {passes} | {_cell(tools, 70)} | {len(run.get('invalid_output_retries') or []) or '-'} | "
                   f"{d['answer_chars'] if d['answer_chars'] is not None else '-'} |")
    out.append("")
    for index, d in enumerate(result["delegations"], 1):
        run = d["run"]
        if not run or not run.get("found"):
            out += [f"**PA turn {index}** `{d['delegation_id']}` turn `{d['turn_id'] or '-'}`: no Symphonia run journal joined.", ""]
            continue
        out += [f"**PA turn {index}** `{d['delegation_id']}` run `{run['run']}`: status {run.get('status')}, {run.get('steps')} steps, total {_f(run.get('total_s'))} s, "
                f"model `{run.get('model')}` (config `{run.get('model_key')}`), reasoning requested `{(run.get('reasoning') or {}).get('requested')}` -> effective "
                f"`{(run.get('reasoning') or {}).get('effective')}` (provider `{(run.get('reasoning') or {}).get('provider_value')}`).", ""]
        if run.get("passes"):
            out += ["| Step | Mode | wall | cli | outside cli | prepare | resume bytes |", "|---|---|---|---|---|---|---|"]
            for p in run["passes"]:
                out.append(f"| {p['step']} | {p['mode']} | {_f(p['wall_ms'], 0)} ms | {_f(p['cli_ms'], 0)} ms | {_f(p['outside_cli_ms'], 0)} ms | "
                           f"{_f(p['prepare_ms'], 0) if p['prepare_ms'] is not None else 'n/a (no S05 timing)'} ms | {p['resume_bytes']} |")
            out.append("")
        for retry in run.get("invalid_output_retries") or []:
            out += [f"- output rejected at step {retry['step']} (`{retry['reason_code']}`): the pass was repeated.", ""]
    if result["speech_runs"]:
        out += ["### Speech-brain runs in the window", "", "| Start (UTC) | Run | Total | Passes | Model | Effort | Final answer |", "|---|---|---|---|---|---|---|"]
        for run in result["speech_runs"]:
            out.append(f"| {_hms(_parse(run.get('start')))} | `{run['run']}` | {_f(run.get('total_s'))} s | {len(run.get('passes') or []) or run.get('model_calls') or '-'} | {run.get('model') or '-'} | "
                       f"{(run.get('reasoning') or {}).get('effective') or '-'} | {_cell(run.get('final_answer'), 80)} |")
        passes = [len(run.get("passes") or []) or run.get("model_calls") or 0 for run in result["speech_runs"]]
        out += ["", f"Speech run passes: {sum(passes)} over {len(passes)} runs ({sum(passes) / len(passes):.1f} per run, max {max(passes)}; a pass beyond the first is a repeated output).", ""]
    server = result.get("server_log")
    if server is not None:
        out += ["### Symphonia server log, warnings and errors in the window", ""]
        if not server["available"]:
            out += [f"Not available ({server['folder']}).", ""]
        elif not server["groups"]:
            out += ["None.", ""]
        else:
            out += ["| Severity | Count | Message |", "|---|---|---|"]
            out += [f"| {g['severity']} | {g['count']} | {_cell(g['message'], 140)} |" for g in server["groups"][:12]]
            out.append("")

    out += ["## 6. Latency tables (bench)", ""]
    summary = result["report"]["summary"]
    out += ["| Measure | n | p50 (s) | p95 (s) | max (s) |", "|---|---|---|---|---|"]
    for key in ("chit_chat_speech_end_to_first_audio_s", "delegated_speech_end_to_first_audio_s", "ack_audio_after_delegation_s", "pa_dispatch_s", "pa_turn_s",
                "pa_done_to_spoken_s", "first_content_s", "request_to_answer_s"):
        stat = summary[key]
        out.append(f"| {key} | {stat['n']} | {_f(stat['p50'])} | {_f(stat['p95'])} | {_f(stat['max'])} |")
    out.append("")
    return "\n".join(out) + "\n"


def to_json(result: dict[str, Any]) -> str:
    def clean(value: Any) -> Any:
        if isinstance(value, datetime):
            return _iso(value)
        if isinstance(value, dict):
            if "_t" in value and "kind" in value and "data" in value:  # a raw trace event
                return {"ts": value.get("ts"), "kind": value["kind"], "data": clean(value["data"])}
            return {k: clean(v) for k, v in value.items() if k != "_t"}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        return value

    return json.dumps(clean(result), ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- entry


def audit_memory(symphonia: Path | None, events: list[dict[str, Any]], *, now: datetime | None = None) -> str:
    """`--audit-memory` : what the voice's memory stores hold right now (read-only).

    Symphonia: every `maestro_speech_*` table of `.symphonia/displayer_runtime.sqlite` (rows, bytes of text, oldest / newest timestamp column
    value). Jarvis: what each session start served (`voice.initial_context.served`: messages, roles, bytes, hash) and the quiet re-brief relayed."""

    import sqlite3

    now = now or datetime.now(timezone.utc)
    out = ["# Maestro memory audit", ""]
    if symphonia is not None:
        db = symphonia / ".symphonia" / "displayer_runtime.sqlite"
        out += ["## Symphonia Speech stores", "", f"Source: `{db}`", ""]
        if not db.is_file():
            out += ["Not available.", ""]
        else:
            try:
                con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
                tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name like 'maestro_speech_%' order by name")]
                out += ["| Store | Rows | Text bytes | Oldest | Newest | Oldest age |", "|---|---|---|---|---|---|"]
                for table in tables:
                    columns = [r[1] for r in con.execute(f'pragma table_info("{table}")')]
                    rows = con.execute(f'select * from "{table}"').fetchall()
                    size = sum(len(str(v).encode("utf-8")) for row in rows for v in row if isinstance(v, str))
                    stamps: list[datetime] = []
                    for index, name in enumerate(columns):
                        if re.search(r"(_at|updated|created|timestamp|ts)$", name):
                            for row in rows:
                                value = row[index]
                                if isinstance(value, str):
                                    try:
                                        stamps.append(bench.parse_ts(value))
                                    except (ValueError, TypeError):
                                        pass
                    oldest, newest = (min(stamps), max(stamps)) if stamps else (None, None)
                    age = f"{(now - oldest).total_seconds() / 3600:.1f} h" if oldest else "-"
                    out.append(f"| `{table}` | {len(rows)} | {size} | {_iso(oldest) or '-'} | {_iso(newest) or '-'} | {age} |")
                con.close()
            except sqlite3.Error as exc:
                out += [f"Unreadable: {exc}"]
            out.append("")
    out += ["## Jarvis session starts (`voice.initial_context.served`)", ""]
    served = sorted(_kind(events, "voice.initial_context.served"), key=_t)
    if not served:
        out += ["None in this trace (pre-S16d, or no session opened).", ""]
    else:
        out += ["| Start (UTC) | Messages | Roles | Bytes | Hash |", "|---|---|---|---|---|"]
        for e in served:
            messages = e["data"].get("messages") or []
            out.append(f"| {_hms(_t(e))} | {len(messages)} | {', '.join(str(m.get('role')) for m in messages)} | "
                       f"{sum(len(str(m.get('text') or '').encode('utf-8')) for m in messages)} | {e['data'].get('hash')} |")
        out.append("")
    relays = [e for e in _kind(events, "core.brain.symphonia.speech.relayed") if e["data"].get("delivery") == "quiet"]
    out += [f"Quiet re-brief relays in this trace: {len(relays)} ({sum(int(e['data'].get('chars') or 0) for e in relays)} chars).", ""]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review a live Maestro session end to end (read-only).")
    parser.add_argument("--trace", type=Path, default=DEFAULT_TRACE, help="runtime/trace.jsonl (default: this checkout's)")
    parser.add_argument("--launch", type=int, default=None, help="N-th launch (-1 = last, the default)")
    parser.add_argument("--since", help="window start, ISO 8601 (UTC if no zone)")
    parser.add_argument("--until", help="window end, ISO 8601")
    parser.add_argument("--out", type=Path, help="write the review here instead of stdout")
    parser.add_argument("--json", action="store_true", help="JSON instead of Markdown")
    parser.add_argument("--symphonia", type=Path, default=None, help=f"Symphonia checkout (default: $SYMPHONIA_ROOT or {DEFAULT_SYMPHONIA})")
    parser.add_argument("--no-symphonia", action="store_true", help="do not read any Symphonia source")
    parser.add_argument("--audit-memory", action="store_true",
                        help="print the size and the oldest live item of every memory store feeding the voice (Symphonia Speech ledger, Jarvis initial context)")
    args = parser.parse_args(argv)

    if args.audit_memory:
        root = None if args.no_symphonia else (args.symphonia or DEFAULT_SYMPHONIA)
        events_for_audit = list(bench.read_events(args.trace)) if args.trace.exists() else []
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(audit_memory(root, events_for_audit))
        return 0
    if not args.trace.exists():
        print(f"trace not found: {args.trace}", file=sys.stderr)
        return 2
    events = list(bench.read_events(args.trace))
    if args.since or args.until:
        begin = bench.parse_ts(args.since) if args.since else None
        end = bench.parse_ts(args.until) if args.until else None
    else:
        begin, end = bench.launch_window(events, -1 if args.launch is None else args.launch)
    window_events = [e for e in events if (begin is None or _t(e) >= begin) and (end is None or _t(e) < end)]
    window = f"{begin.isoformat() if begin else 'start'} -> {end.isoformat() if end else 'end of trace'}"
    window_end = end or (_t(window_events[-1]) if window_events else None)
    symphonia = None if args.no_symphonia else (args.symphonia or DEFAULT_SYMPHONIA)
    if symphonia is not None and not symphonia.is_dir():
        symphonia = None
    result = review(window_events, window=window, window_end=window_end, symphonia=symphonia, begin=begin)
    text = to_json(result) if args.json else render_markdown(result)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"review written: {args.out} ({len(text)} chars)", file=sys.stderr)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
