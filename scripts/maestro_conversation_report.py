#!/usr/bin/env python3
"""Banc de latence de la conversation Maestro (task `maestro-fluid-conversation`, Slice 01).

Lit `runtime/trace.jsonl` (lecture seule) et imprime, par échange et par demande déléguée, ce que la
personne a dit, ce que la voix a dit, si c'était délégué, et les délais :

    python scripts/maestro_conversation_report.py                       # dernier lancement
    python scripts/maestro_conversation_report.py --launch -2           # avant-dernier lancement
    python scripts/maestro_conversation_report.py --since 2026-12-14T18:04Z --until 2026-12-15T22:15Z
    python scripts/maestro_conversation_report.py --trace chemin/trace.jsonl --json

Correspondance des événements (traces réelles de Maestro, vérifiée le 2026-12-15) :

* demande déléguée    : `voice.live.delegation` `status=offered` (la voix appelle l'outil) puis
                        `status=brain_turn_submitted` (la demande part au PA) ; clé = `correlation_id`
                        (`live:<conversation>:item_<id>`) ;
* tour du PA          : `core.brain.symphonia.turn_dispatched` -> `core.brain.symphonia.turn_completed`
                        (et `core.brain.latency.work_completed.elapsed_ms`, cumul côté Core) ;
* réponse dite        : premier `voice.speech.started` `kind=result` de la même `correlation_id` après
                        la demande (`speech_publication:*` aujourd'hui) ; les `kind=ack` sont des accusés ;
* échange vocal       : `voice.live.exchange` (`user_text`, `model_text`, `delegated`, `response_ms` =
                        fin de parole -> début de réponse du modèle, `first_audio_ms` = fin de parole ->
                        premier audio) ;
* bavardage           : `voice.live.turn_first_audio` (fin de parole du fournisseur -> premier audio, Slice 04),
                        `kind=chit_chat` = ni délégation ni compte rendu entre les deux ; cible < 1,5 s ;
* accusés vides       : voix (`delegated` + `model_text` court), `voice.speech.started kind=ack`,
                        points d'étape creux (`relayed`, sans `user_text`, <= 60 caractères, pendant
                        qu'une demande attend) ; un VRAI point d'étape (`progress.said`, échange `relayed` avec
                        `progress_appends` > 0) a du contenu : il n'est jamais compté vide, quelle que soit sa longueur ;
* séance fermée       : `live.lifecycle.stopped` (par `session_id`).

Toutes les durées sont en secondes. Les agrégats : médiane et p95 (interpolation linéaire).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import statistics
import sys
import unicodedata
from typing import Any, Iterable, Iterator

DEFAULT_TRACE = Path(__file__).resolve().parents[1] / "runtime" / "trace.jsonl"

#: Cible de la Task : premier mot du bavardage, en secondes après la fin de la parole.
CHIT_CHAT_TARGET_S = 1.5

#: Longueur au-delà de laquelle une parole de la voix pendant l'attente porte du contenu.
CONTENTLESS_MAX_CHARS = 60

#: Acquiescements / relances qui ne doivent jamais être délégués (F3).
ACKNOWLEDGEMENT_WORDS = frozenset(
    {
        "ouais", "oui", "ouai", "ok", "okay", "okey", "d'accord", "daccord", "mm", "mmm", "hum", "hmm", "euh", "um",
        "allo", "allô", "alors", "voila", "voilà", "super", "bien", "tres", "très", "merci", "non", "ah", "oh",
        "bon", "bonjour", "salut", "hello", "yes", "yeah", "mhm", "uh", "huh", "ben", "donc", "et", "la", "là",
    }
)


# --------------------------------------------------------------------------- lecture


def parse_ts(value: str) -> datetime:
    """`2026-12-14T18:04:21.674247+00:00` ou `2026-12-14T18:04Z` -> datetime aware (UTC si absent)."""

    text = str(value).strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_events(path: Path) -> Iterator[dict[str, Any]]:
    """Événements du journal, dans l'ordre ; les lignes vides ou invalides sont sautées."""

    with Path(path).open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("ts") and event.get("kind"):
                try:
                    event["_t"] = parse_ts(event["ts"])
                except ValueError:
                    continue
                if not isinstance(event.get("data"), dict):
                    event["data"] = {}
                yield event


def launch_window(events: list[dict[str, Any]], index: int) -> tuple[datetime | None, datetime | None]:
    """Fenêtre du N-ième lancement (`launcher.start`), -1 = le dernier ; borne haute = lancement suivant."""

    starts = [event["_t"] for event in events if event["kind"] == "launcher.start"]
    if not starts:
        return None, None
    try:
        begin = starts[index]
    except IndexError:
        raise SystemExit(f"lancement {index} introuvable ({len(starts)} lancements dans la trace)")
    later = [moment for moment in starts if moment > begin]
    return begin, (later[0] if later else None)


# --------------------------------------------------------------------------- mesures


def _ms(value: Any) -> float | None:
    return float(value) / 1000.0 if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _delta(later: datetime | None, earlier: datetime | None) -> float | None:
    return round((later - earlier).total_seconds(), 3) if later and earlier else None


def percentile(values: Iterable[float], fraction: float) -> float | None:
    data = sorted(values)
    if not data:
        return None
    if len(data) == 1:
        return data[0]
    position = (len(data) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(data) - 1)
    return data[low] + (data[high] - data[low]) * (position - low)


def summarise(values: Iterable[float | None]) -> dict[str, Any]:
    data = [value for value in values if value is not None]
    return {
        "n": len(data),
        "p50": round(statistics.median(data), 2) if data else None,
        "p95": round(percentile(data, 0.95), 2) if data else None,
        "max": round(max(data), 2) if data else None,
    }


def is_acknowledgement(text: str) -> bool:
    """Vrai si la phrase n'est faite que d'acquiescements / relances (« ouais », « allô », « mm », « ok »)."""

    folded = unicodedata.normalize("NFKC", str(text or "")).lower().replace("’", "'")
    words = [word for word in re.split(r"[\s,.;:!?…\-]+", folded) if word]
    return bool(words) and len(words) <= 4 and all(word in ACKNOWLEDGEMENT_WORDS for word in words)


def build_report(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Transforme les événements d'une fenêtre en échanges + demandes déléguées + synthèse."""

    stopped: dict[str, list[datetime]] = defaultdict(list)
    exchanges: list[dict[str, Any]] = []
    boundaries: list[dict[str, Any]] = []
    first_audio_events: list[dict[str, Any]] = []
    by_correlation: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        data = event["data"]
        if event["kind"] == "live.lifecycle.stopped":
            stopped[str(data.get("session_id") or "")].append(event["_t"])
        elif event["kind"] == "voice.live.exchange":
            exchanges.append(event)
        elif event["kind"] == "voice.live.turn_first_audio":
            first_audio_events.append(event)
        elif event["kind"] == "voice.live.request_boundary" and data.get("text"):
            boundaries.append(event)
        correlation = data.get("correlation_id")
        if correlation:
            by_correlation[str(correlation)].append(event)

    requests: list[dict[str, Any]] = []
    for event in events:
        data = event["data"]
        if event["kind"] != "voice.live.delegation" or data.get("status") != "brain_turn_submitted":
            continue
        correlation = str(data.get("correlation_id") or "")
        related = by_correlation.get(correlation, [])
        submitted = event["_t"]

        def first(kind: str, predicate=lambda e: True, after: datetime | None = None):
            for candidate in related:
                if candidate["kind"] == kind and predicate(candidate) and (after is None or candidate["_t"] >= after):
                    return candidate
            return None

        offered = first("voice.live.delegation", lambda e: e["data"].get("status") == "offered")
        ack_audio = first("voice.live.delegation", lambda e: e["data"].get("status") == "first_audio")
        dispatched = first("core.brain.symphonia.turn_dispatched")
        completed = first("core.brain.symphonia.turn_completed", after=submitted)
        work = first("core.brain.latency.work_completed")
        started_t = (offered or event)["_t"]
        answer = first("voice.speech.started", lambda e: e["data"].get("kind") == "result", after=started_t)
        ack_started = [
            candidate for candidate in related
            if candidate["kind"] == "voice.speech.started" and candidate["data"].get("kind") == "ack" and candidate["_t"] >= started_t
        ]
        reflex_said = [c for c in related if c["kind"] == "core.brain.symphonia.ack.reflex_said"]
        progress_said = [c for c in related if c["kind"] == "core.brain.symphonia.progress.said"]
        session_id = str(data.get("session_id") or "")
        closed = next((moment for moment in sorted(stopped.get(session_id, [])) if moment >= started_t), None)
        # Dernière chose connue de la demande : réponse dite, sinon fermeture de séance, sinon fin de fenêtre.
        horizon = answer["_t"] if answer else (closed or (events[-1]["_t"] if events else started_t))

        delegated_exchange = next(
            (
                ex for ex in exchanges
                if ex["data"].get("delegated") and correlation.rsplit(":", 1)[-1] in (ex["data"].get("delegation_ids") or [])
            ),
            None,
        )
        exchange_data = delegated_exchange["data"] if delegated_exchange else {}
        user_text = str(exchange_data.get("user_text") or "")
        voice_ack_text = str(exchange_data.get("model_text") or "")
        # Points d'étape creux dits par la voix pendant l'attente (échange `relayed`, sans parole de la personne).
        backchannels = [
            ex for ex in exchanges
            if not ex["data"].get("delegated")
            and not ex["data"].get("progress_appends")  # a real progress point (Slice 06, F5) has content: not empty
            and not ex["data"].get("user_text")
            and ex["data"].get("model_text")
            and len(str(ex["data"]["model_text"])) <= CONTENTLESS_MAX_CHARS
            and ex["data"].get("session_id") == data.get("session_id")
            and started_t <= ex["_t"] <= horizon
        ]
        # Ce que la personne venait de dire quand la voix a délégué : l'échange délégué (clos plus tard, il peut
        # avoir absorbé la parole suivante) + l'énoncé brut vu par la frontière de demande / l'échange réflexe.
        recent = sorted(
            (
                candidate for candidate in [*boundaries, *exchanges]
                if candidate["data"].get("session_id") == data.get("session_id")
                and 0 <= (started_t - candidate["_t"]).total_seconds() <= 10
                and (candidate["kind"] == "voice.live.request_boundary" or candidate["data"].get("kind") == "reflex")
            ),
            key=lambda candidate: candidate["_t"],
        )
        # Seul le dernier énoncé compte (les bribes d'un même discours s'accumulent dans la frontière).
        heard_before = [
            str(recent[-1]["data"].get("text") or recent[-1]["data"].get("user_text") or "")
        ] if recent else []
        voice_ack = 1 if voice_ack_text and len(voice_ack_text) <= CONTENTLESS_MAX_CHARS else 0
        publication_queued = first(
            "voice.speech.queued", lambda e: e["data"].get("kind") == "result", after=started_t
        )
        lost = answer is None
        late_after_close = bool(
            closed and publication_queued and publication_queued["_t"] >= closed
        ) or bool(closed and completed and completed["_t"] >= closed and lost)

        requests.append(
            {
                "offered_at": (offered or event)["ts"],
                "correlation_id": correlation,
                "session_id": session_id,
                "user_text": user_text,
                "voice_ack_text": voice_ack_text,
                "acknowledgement_delegated": is_acknowledgement(user_text) or any(is_acknowledgement(text) for text in heard_before),
                "heard_before_delegation": heard_before,
                "ack_first_audio_s": _ms((ack_audio or {}).get("data", {}).get("first_audio_ms")),
                "submit_s": _ms(data.get("submit_ms")),
                "pa_dispatch_s": _delta(dispatched["_t"] if dispatched else None, submitted),
                "pa_turn_s": _delta(completed["_t"] if completed else None, dispatched["_t"] if dispatched else None),
                "pa_work_s": _ms((work or {}).get("data", {}).get("elapsed_ms")),
                "pa_done_to_spoken_s": _delta(answer["_t"] if answer else None, completed["_t"] if completed else None),
                "request_to_answer_s": _delta(answer["_t"] if answer else None, started_t),
                "first_content_s": _delta(answer["_t"] if answer else None, started_t),
                "first_content_via": (answer["data"].get("work_id") or "").split(":")[0] if answer else None,
                "answer_lost": lost,
                "answer_after_close": late_after_close,
                "session_closed_before_answer": bool(
                    closed and (answer is None or answer["_t"] >= closed) and (completed is None or completed["_t"] >= closed)
                ),
                "empty_acks": voice_ack + len(ack_started) + len(backchannels),
                "progress_updates": len(progress_said),
                "empty_ack_detail": {
                    "voice_ack": voice_ack,
                    "reflex_said": len(reflex_said),
                    "ack_speech_started": len(ack_started),
                    "backchannels": len(backchannels),
                },
                "backchannel_texts": [str(ex["data"]["model_text"]) for ex in backchannels],
            }
        )

    exchange_rows = [
        {
            "ts": event["ts"],
            "kind": event["data"].get("kind"),
            "close_reason": event["data"].get("close_reason"),
            "delegated": bool(event["data"].get("delegated")),
            "user_text": str(event["data"].get("user_text") or ""),
            "voice_text": str(event["data"].get("model_text") or ""),
            "response_s": _ms(event["data"].get("response_ms")),
            "first_audio_s": _ms(event["data"].get("first_audio_ms")),
            "duration_s": _ms(event["data"].get("duration_ms")),
        }
        for event in exchanges
    ]

    chit_chat = [_ms(e["data"].get("speech_end_to_first_audio_ms")) for e in first_audio_events
                 if e["data"].get("kind") == "chit_chat"]
    chit_chat = [value for value in chit_chat if value is not None]
    answered = [request for request in requests if not request["answer_lost"]]
    heard = [row for row in exchange_rows if row["user_text"]]
    summary = {
        "requests": len(requests),
        "exchanges": len(exchange_rows),
        "exchanges_with_person_speech": len(heard),
        "delegated_speech_end_to_first_audio_s": summarise(row["first_audio_s"] for row in heard if row["delegated"]),
        "delegated_speech_end_to_model_response_s": summarise(row["response_s"] for row in heard if row["delegated"]),
        "speech_end_to_first_audio_s": summarise(row["first_audio_s"] for row in heard),
        "speech_end_to_model_response_s": summarise(row["response_s"] for row in heard),
        "chit_chat_speech_end_to_first_audio_s": summarise(chit_chat),
        "chit_chat_over_target": sum(1 for value in chit_chat if value >= CHIT_CHAT_TARGET_S),
        "ack_audio_after_delegation_s": summarise(request["ack_first_audio_s"] for request in requests),
        "pa_dispatch_s": summarise(request["pa_dispatch_s"] for request in requests),
        "pa_turn_s": summarise(request["pa_turn_s"] for request in requests),
        "pa_work_s": summarise(request["pa_work_s"] for request in requests),
        "pa_done_to_spoken_s": summarise(request["pa_done_to_spoken_s"] for request in answered),
        "first_content_s": summarise(request["first_content_s"] for request in answered),
        "request_to_answer_s": summarise(request["request_to_answer_s"] for request in answered),
        "answers_lost": sum(1 for request in requests if request["answer_lost"]),
        "answers_after_close": sum(1 for request in requests if request["answer_after_close"]),
        "empty_acks_total": sum(request["empty_acks"] for request in requests),
        "empty_acks_per_request": round(sum(request["empty_acks"] for request in requests) / len(requests), 2) if requests else 0.0,
        "requests_with_more_than_one_empty_ack": sum(1 for request in requests if request["empty_acks"] > 1),
        "progress_updates_total": sum(request["progress_updates"] for request in requests),
        "delegated_backchannels": sum(request["empty_ack_detail"]["backchannels"] for request in requests),
        "acknowledgements_delegated": sum(1 for request in requests if request["acknowledgement_delegated"]),
    }
    return {"summary": summary, "requests": requests, "exchanges": exchange_rows}


# --------------------------------------------------------------------------- rendu


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def _cut(text: str, size: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= size else text[: size - 1] + "…"


def render_markdown(report: dict[str, Any], window: str) -> str:
    summary = report["summary"]
    lines = [f"# Maestro — rapport de conversation ({window})", ""]
    lines += [
        "## Demandes déléguées",
        "",
        "| # | Demandée (UTC) | Dit par la personne | Accusé voix | PA dispatch | Tour PA | PA -> dit | **Demande -> réponse** | Accusés vides | Réponse |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for index, request in enumerate(report["requests"], 1):
        state = "perdue" if request["answer_lost"] else ("dite" if not request["answer_after_close"] else "dite à la séance suivante")
        if request["answer_lost"] and request["session_closed_before_answer"]:
            state = "perdue (séance fermée)"
        lines.append(
            f"| {index} | {request['offered_at'][5:19].replace('T', ' ')} | {_cut(request['user_text'], 50) or '—'} | "
            f"{_cut(request['voice_ack_text'], 25) or '—'} | {_fmt(request['pa_dispatch_s'])} | {_fmt(request['pa_turn_s'])} | "
            f"{_fmt(request['pa_done_to_spoken_s'])} | **{_fmt(request['request_to_answer_s'])}** | {request['empty_acks']} | {state} |"
        )
    lines += ["", "## Synthèse", "", "| Mesure | n | p50 (s) | p95 (s) | max (s) |", "|---|---|---|---|---|"]
    labels = [
        ("delegated_speech_end_to_first_audio_s", "Fin de parole -> premier audio de la voix, échanges délégués (fiable)"),
        ("delegated_speech_end_to_model_response_s", "Fin de parole -> début de réponse du modèle, échanges délégués (fiable)"),
        ("speech_end_to_first_audio_s", "Idem, tous échanges avec parole (fragmentaire : bribes de parole, indicatif seulement)"),
        ("speech_end_to_model_response_s", "Idem, début de réponse du modèle (fragmentaire, indicatif seulement)"),
        ("chit_chat_speech_end_to_first_audio_s", f"Bavardage : fin de parole -> premier audio (cible < {CHIT_CHAT_TARGET_S} s)"),
        ("ack_audio_after_delegation_s", "Délégation -> premier audio d'accusé"),
        ("pa_dispatch_s", "Soumission -> tour transmis au PA"),
        ("pa_turn_s", "Tour du PA (transmis -> réponse reçue)"),
        ("pa_work_s", "Tour du PA (`work_completed`, côté Core)"),
        ("pa_done_to_spoken_s", "PA terminé -> réponse dite"),
        ("first_content_s", "Demande -> premier mot de contenu"),
        ("request_to_answer_s", "Demande -> début de la réponse"),
    ]
    for key, label in labels:
        stat = summary[key]
        lines.append(f"| {label} | {stat['n']} | {_fmt(stat['p50'])} | {_fmt(stat['p95'])} | {_fmt(stat['max'])} |")
    lines += [
        "",
        f"- Demandes déléguées : **{summary['requests']}** ; échanges vocaux : {summary['exchanges']} "
        f"(dont {summary['exchanges_with_person_speech']} avec parole de la personne).",
        f"- Réponses jamais dites : **{summary['answers_lost']}** ; réponses publiées après fermeture de séance : {summary['answers_after_close']}.",
        f"- Accusés sans contenu : **{summary['empty_acks_total']}** au total, {summary['empty_acks_per_request']} par demande "
        f"({summary['requests_with_more_than_one_empty_ack']} demandes en ont plus d'un).",
        f"- Points d'étape réels dits (avec contenu, jamais comptés vides) : **{summary['progress_updates_total']}**.",
        f"- Points d'étape creux délégués (rétro-canaux « j'y travaille ») : **{summary['delegated_backchannels']}**.",
        f"- Bavardage au-dessus de la cible ({CHIT_CHAT_TARGET_S} s) : **{summary['chit_chat_over_target']}** sur "
        f"{summary['chit_chat_speech_end_to_first_audio_s']['n']}.",
        f"- Acquiescements / relances délégués : **{summary['acknowledgements_delegated']}**.",
        "",
        "## Échanges",
        "",
        "| Heure (UTC) | Délégué | Personne | Voix | Fin de parole -> audio (s) |",
        "|---|---|---|---|---|",
    ]
    for row in report["exchanges"]:
        lines.append(
            f"| {row['ts'][5:19].replace('T', ' ')} | {'oui' if row['delegated'] else 'non'} | {_cut(row['user_text'], 60) or '—'} | "
            f"{_cut(row['voice_text'], 70) or '—'} | {_fmt(row['first_audio_s'])} |"
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- entrée


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rapport de latence de la conversation Maestro (lecture seule).")
    parser.add_argument("--trace", type=Path, default=DEFAULT_TRACE, help="runtime/trace.jsonl (défaut : celui de ce dépôt)")
    parser.add_argument("--launch", type=int, default=None, help="N-ième lancement (-1 = le dernier) ; défaut si aucune fenêtre : -1")
    parser.add_argument("--since", help="début de fenêtre ISO 8601 (UTC si sans fuseau)")
    parser.add_argument("--until", help="fin de fenêtre ISO 8601")
    parser.add_argument("--json", action="store_true", help="sortie JSON au lieu de Markdown")
    args = parser.parse_args(argv)

    if not args.trace.exists():
        print(f"trace introuvable : {args.trace}", file=sys.stderr)
        return 2
    events = list(read_events(args.trace))
    begin = end = None
    if args.since or args.until:
        begin = parse_ts(args.since) if args.since else None
        end = parse_ts(args.until) if args.until else None
    else:
        begin, end = launch_window(events, -1 if args.launch is None else args.launch)
    window_events = [e for e in events if (begin is None or e["_t"] >= begin) and (end is None or e["_t"] < end)]
    window = f"{begin.isoformat() if begin else 'début'} -> {end.isoformat() if end else 'fin de trace'}"
    report = build_report(window_events)
    report["window"] = window
    sys.stdout.reconfigure(encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(render_markdown(report, window))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
