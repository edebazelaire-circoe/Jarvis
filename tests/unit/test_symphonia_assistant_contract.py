"""Contrat client du mode assistant Symphonia (`jarvis/domain/symphonia_assistant.py`).

Les fixtures de `tests/fixtures/symphonia_assistant/` sont les copies conformes de celles du dépôt Symphonia
(`tests/fixtures/maestro_interface/`, épinglées sur le registre d'enveloppes de `docs/concepts/maestro-interface.md`
§ 12), plus les trois blocs `assistant_status_*.json` propres à Jarvis. Ces tests tiennent :

- l'aller-retour exact des enveloppes fermées et la lecture tolérante des réponses ouvertes ;
- le refus des enveloppes invalides (clé inconnue sur un objet fermé, borne dépassée, écho manquant…) ;
- le résolveur de mode : explicite, jamais de retour silencieux au cerveau local ;
- la règle de lecture d'une erreur et la réaction à chaque code ;
- qu'aucun jeton ni cookie n'apparaît dans un `repr` ou un message d'erreur.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from jarvis.domain import symphonia_assistant as sa
from jarvis.domain.errors import ConfigurationError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "symphonia_assistant"
NOW = datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
TOKEN = "Abc_DEF-ghi_JKL-mno_PQR-stu_VWX-yz0123456789"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------- aller-retour des fixtures


CLOSED_ROUND_TRIPS = [
    ("session_register_request.json", sa.SessionRegistration),
    ("session_register_response.json", sa.RegistrationResponse),
    ("actions_poll_response_empty.json", sa.ActionsPoll),
    ("actions_poll_response.json", sa.ActionsPoll),
    ("actions_poll_response_announcement.json", sa.ActionsPoll),
    # Slice 13 agent-delegation-module-v1 : `interrupt` et `source`, additifs (même forme que la fixture Symphonia
    # `tests/fixtures/maestro_interface/actions_poll_response_event.json`).
    ("actions_poll_response_event.json", sa.ActionsPoll),
    # Slice 15 agent-delegation-module-v1 : `question_opened`, une question du grill (copie à l'octet de la fixture
    # Symphonia `tests/fixtures/maestro_interface/actions_poll_response_question_opened.json`).
    ("actions_poll_response_question_opened.json", sa.ActionsPoll),
    ("action_result_ok.json", sa.ActionResult),
    ("action_result_denied.json", sa.ActionResult),
    ("turn_dispatch_request.json", sa.TurnDispatch),
    ("turn_dispatch_greeting_request.json", sa.TurnDispatch),
    ("turn_stop_request.json", sa.TurnStop),
    ("assistant_status_local.json", sa.AssistantConnectionStatus),
    ("assistant_status_ready.json", sa.AssistantConnectionStatus),
    ("assistant_status_degraded.json", sa.AssistantConnectionStatus),
]


@pytest.mark.parametrize(("name", "kind"), CLOSED_ROUND_TRIPS, ids=[name for name, _ in CLOSED_ROUND_TRIPS])
def test_closed_fixture_round_trips_byte_for_byte(name: str, kind: type) -> None:
    payload = load(name)
    assert kind.from_payload(payload).to_payload() == payload


def test_dispatch_response_is_read_tolerantly_and_requires_the_echo() -> None:
    payload = load("turn_dispatch_response.json")
    dispatched = sa.TurnDispatched.from_payload(payload, expected_session_id=payload["maestro_session_id"])
    assert dispatched.turn_id == payload["turn_id"]
    assert dispatched.conversation_id == payload["session_id"]
    assert dispatched.pending is True and dispatched.replayed is False
    assert sa.TurnDispatched.from_payload(dispatched.to_payload()) == dispatched
    payload["future_field"] = {"ignored": True}  # une clé ajoutée par un serveur plus récent est ignorée
    assert sa.TurnDispatched.from_payload(payload) == dispatched


@pytest.mark.parametrize("echo", [None, "mae_another_session_0000000000000000"])
def test_a_missing_or_foreign_echo_is_a_protocol_mismatch(echo: str | None) -> None:
    payload = load("turn_dispatch_response.json")
    expected = payload["maestro_session_id"]
    if echo is None:
        del payload["maestro_session_id"]
    else:
        payload["maestro_session_id"] = echo
    with pytest.raises(sa.WireError) as caught:
        sa.TurnDispatched.from_payload(payload, expected_session_id=expected)
    assert caught.value.code == "maestro_echo_missing"
    reaction, reason = sa.classify_refusal(sa.Refusal(200, caught.value.code))
    assert (reaction, reason) == (sa.RefusalReaction.DEGRADE, sa.DegradedReason.PROTOCOL_MISMATCH)


def test_turn_poll_fixtures_give_what_jarvis_reads() -> None:
    pending = sa.TurnOutcome.from_payload(load("turn_poll_pending.json"))
    done = sa.TurnOutcome.from_payload(load("turn_poll_done.json"))
    failed = sa.TurnOutcome.from_payload(load("turn_poll_failed.json"))
    assert pending.status is sa.TurnStatus.PENDING and pending.failure is None
    assert done.answer == load("turn_poll_done.json")["message"]["content"] and done.failure is None
    assert failed.error_code == "harness_not_found" and failed.failure is sa.TurnFailure.TURN_FAILED
    stopped = load("turn_poll_failed.json")
    stopped["error"] = {"code": sa.TURN_STOPPED_CODE, "message": "Arrêté à votre demande."}
    assert sa.TurnOutcome.from_payload(stopped).failure is sa.TurnFailure.TURN_STOPPED
    for outcome in (pending, done, failed):
        assert sa.TurnOutcome.from_payload(outcome.to_payload()) == outcome


def test_registration_response_exposes_the_assistant_and_refused_capabilities() -> None:
    response = sa.RegistrationResponse.from_payload(load("session_register_response.json"))
    assert response.assistant.display_name == "Alfred"
    assert response.session.capabilities == ("calendar_list",)
    assert response.session.refused_capabilities[0].code == "maestro_capability_side_effect_refused"
    assert response.session.lease_expires_at == datetime(2026, 11, 27, 18, 1, tzinfo=timezone.utc)


def test_server_responses_tolerate_added_keys() -> None:
    payload = load("session_register_response.json")
    payload["future"] = 1
    payload["session"]["future"] = 2
    payload["assistant"]["future"] = 3
    assert sa.RegistrationResponse.from_payload(payload).assistant.agent_id == "alfred"
    poll = load("actions_poll_response.json")
    poll["actions"][0]["future"] = 4
    assert sa.ActionsPoll.from_payload(poll).actions[0].capability == "calendar_list"


def test_announcements_are_optional_tolerant_and_rejected_one_by_one() -> None:
    """§ 6.5 : clé absente sans annonce (jamais `[]`), genre inconnu gardé, annonce hors forme écartée seule."""

    empty = sa.ActionsPoll.from_payload(load("actions_poll_response.json"))
    assert empty.announcements == () and "announcements" not in empty.to_payload()
    poll = load("actions_poll_response_announcement.json")
    [item] = sa.ActionsPoll.from_payload(poll).announcements
    assert item.kind == sa.ANNOUNCEMENT_KIND_MISSION_REPORT and item.content.startswith("C'est bon")
    future = copy.deepcopy(poll)
    future["announcements"][0]["kind"] = "future_kind"
    assert sa.ActionsPoll.from_payload(future).announcements[0].kind == "future_kind"
    broken = copy.deepcopy(poll)
    broken["announcements"].insert(0, {**poll["announcements"][0], "announcement_id": "nope", "extra": 1})
    parsed = sa.ActionsPoll.from_payload(broken)
    assert [a.announcement_id for a in parsed.announcements] == [poll["announcements"][0]["announcement_id"]]
    assert parsed.rejected_announcements == 1


def test_action_request_deadline_is_honoured() -> None:
    action = sa.ActionsPoll.from_payload(load("actions_poll_response.json")).actions[0]
    assert not action.expired(action.deadline.replace(second=44))
    assert action.expired(action.deadline)


def test_the_tool_name_is_the_dotted_maestro_family() -> None:
    registration = sa.SessionRegistration.from_payload(load("session_register_request.json"))
    assert [item.tool_name for item in registration.capabilities] == ["maestro.calendar_list"]


# ---------------------------------------------------------------------- refus des enveloppes invalides


def _mutated(name: str, path: tuple, value: object) -> dict:
    payload = copy.deepcopy(load(name))
    target = payload
    for key in path[:-1]:
        target = target[key]
    if value is KeyError:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return payload


INVALID = [
    ("unknown key on a closed request", "session_register_request.json", ("surprise",), True, sa.SessionRegistration),
    ("wrong interface", "session_register_request.json", ("interface",), "jarvis", sa.SessionRegistration),
    ("lease too short", "session_register_request.json", ("lease_seconds",), 10, sa.SessionRegistration),
    ("lease is a bool", "session_register_request.json", ("lease_seconds",), True, sa.SessionRegistration),
    ("bad platform", "session_register_request.json", ("client", "platform"), "beos", sa.SessionRegistration),
    ("short instance id", "session_register_request.json", ("client", "instance_id"), "x", sa.SessionRegistration),
    ("capability name with a dot", "session_register_request.json", ("capabilities", 0, "name"), "calendar.list",
     sa.SessionRegistration),
    ("capability side effect unknown", "session_register_request.json", ("capabilities", 0, "side_effect"), "maybe",
     sa.SessionRegistration),
    ("schema not an object", "session_register_request.json", ("capabilities", 0, "input_schema"), {"type": "array"},
     sa.SessionRegistration),
    ("timeout too long", "session_register_request.json", ("capabilities", 0, "timeout_seconds"), 61,
     sa.SessionRegistration),
    ("output example missing", "session_register_request.json", ("capabilities", 0, "output_example"), KeyError,
     sa.SessionRegistration),
    ("protocol version 2", "session_register_response.json", ("protocol_version",), 2, sa.RegistrationResponse),
    ("not ok", "session_register_response.json", ("ok",), False, sa.RegistrationResponse),
    ("instant without Z", "session_register_response.json", ("session", "lease_expires_at"), "2026-11-27T18:01:00",
     sa.RegistrationResponse),
    ("module flag unknown", "session_register_response.json", ("assistant", "maestro_module"), "yes",
     sa.RegistrationResponse),
    ("action without deadline", "actions_poll_response.json", ("actions", 0, "deadline"), KeyError, sa.ActionsPoll),
    ("action arguments not an object", "actions_poll_response.json", ("actions", 0, "arguments"), [1],
     sa.ActionsPoll),
    ("ok result with an error", "action_result_ok.json", ("error",), {"code": "x", "message": ""}, sa.ActionResult),
    ("refused result without error", "action_result_denied.json", ("error",), KeyError, sa.ActionResult),
    ("unknown result status", "action_result_denied.json", ("status",), "maybe", sa.ActionResult),
    ("dispatch pins the conversation", "turn_dispatch_request.json", ("session_id",), "home.chat-x", sa.TurnDispatch),
    ("dispatch without the jarvis key", "turn_dispatch_request.json", ("client_request_id",), "browser-1",
     sa.TurnDispatch),
    ("empty message", "turn_dispatch_request.json", ("message",), "   ", sa.TurnDispatch),
    ("done without message", "turn_poll_done.json", ("message",), KeyError, sa.TurnOutcome),
    ("failed without error", "turn_poll_failed.json", ("error",), KeyError, sa.TurnOutcome),
    ("unknown turn status", "turn_poll_pending.json", ("status",), "lost", sa.TurnOutcome),
    ("degraded without reason", "assistant_status_degraded.json", ("reason",), None, sa.AssistantConnectionStatus),
    ("ready with a reason", "assistant_status_ready.json", ("reason",), "auth_required",
     sa.AssistantConnectionStatus),
    ("status with a path", "assistant_status_ready.json", ("symphonia_origin",), "https://symphonia.example.com/x",
     sa.AssistantConnectionStatus),
    ("local status with facts", "assistant_status_local.json", ("connection",), "ready",
     sa.AssistantConnectionStatus),
]


@pytest.mark.parametrize(("label", "name", "path", "value", "kind"), INVALID, ids=[row[0] for row in INVALID])
def test_invalid_envelopes_are_refused(label: str, name: str, path: tuple, value: object, kind: type) -> None:
    del label
    with pytest.raises(sa.WireError):
        kind.from_payload(_mutated(name, path, value))


def test_manifest_bounds_are_enforced() -> None:
    base = sa.CapabilityDescriptor.from_payload(load("session_register_request.json")["capabilities"][0])
    client = sa.ClientIdentity.from_payload(load("session_register_request.json")["client"])
    with pytest.raises(sa.WireError):
        sa.SessionRegistration(client, capabilities=(base, base))
    many = tuple(sa.CapabilityDescriptor(f"cap_{index}", "t", "d", sa.SideEffect.READ, {"type": "object"}, {})
                 for index in range(sa.MAX_CAPABILITIES + 1))
    with pytest.raises(sa.WireError):
        sa.SessionRegistration(client, capabilities=many)
    with pytest.raises(sa.WireError):
        sa.CapabilityDescriptor("big", "t", "d", sa.SideEffect.READ,
                                {"type": "object", "description": "x" * sa.MAX_SCHEMA_BYTES}, {})
    assert sa.SessionRegistration(client).to_payload()["capabilities"] == []


# ---------------------------------------------------------------------- résolveur de mode (PM-D6)


def test_nothing_set_is_local_mode() -> None:
    config = sa.resolve_assistant_mode(environ={})
    assert config == sa.AssistantModeConfig(sa.AssistantMode.LOCAL, None, "default")
    assert config.to_environment() == {sa.ASSISTANT_MODE_ENV: "local"}


def test_cli_symphonia_mode_with_url() -> None:
    config = sa.resolve_assistant_mode(cli_mode="symphonia-assistant", cli_url="https://Symphonia.Example.com:443/",
                                       environ={})
    assert config.is_symphonia and config.source == "cli"
    assert config.symphonia_origin == "https://symphonia.example.com"
    assert config.to_environment() == {sa.ASSISTANT_MODE_ENV: "symphonia",
                                       sa.SYMPHONIA_URL_ENV: "https://symphonia.example.com"}
    assert config.endpoint(sa.SESSIONS_PATH) == "https://symphonia.example.com/api/maestro/sessions"


def test_env_symphonia_mode_and_cli_precedence() -> None:
    env = {sa.ASSISTANT_MODE_ENV: " Symphonia ", sa.SYMPHONIA_URL_ENV: "http://127.0.0.1:8000"}
    config = sa.resolve_assistant_mode(environ=env)
    assert config.source == "env" and config.symphonia_origin == "http://127.0.0.1:8000"
    assert sa.resolve_assistant_mode(cli_mode="local", environ=env).mode is sa.AssistantMode.LOCAL
    assert sa.resolve_assistant_mode(cli_mode="symphonia-assistant", cli_url="http://localhost:9000",
                                     environ=env).symphonia_origin == "http://localhost:9000"


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"cli_mode": "symphonia-assistant"}, "symphonia_url_missing"),
    ({"environ": {sa.ASSISTANT_MODE_ENV: "symphonia"}}, "symphonia_url_missing"),
    ({"cli_mode": "symphonia-assistant", "cli_url": "ftp://host"}, "symphonia_url_invalid"),
    ({"cli_mode": "symphonia-assistant", "cli_url": "https://host/api"}, "symphonia_url_invalid"),
    ({"cli_mode": "symphonia-assistant", "cli_url": "https://user:pw@host"}, "symphonia_url_invalid"),
    ({"cli_mode": "symphonia-assistant", "cli_url": "http://192.168.1.5:8000"}, "symphonia_url_insecure"),
    ({"cli_mode": "symphonia-assistant", "cli_url": "http://symphonia.example.com"}, "symphonia_url_insecure"),
    ({"cli_mode": "symphonia"}, "assistant_mode_invalid"),
    ({"environ": {sa.ASSISTANT_MODE_ENV: "symphonia-assistant"}}, "assistant_mode_invalid"),
    ({"cli_url": "https://host"}, "symphonia_url_without_mode"),
])
def test_assistant_mode_errors_are_explicit_never_a_silent_local_fallback(kwargs: dict, code: str) -> None:
    kwargs.setdefault("environ", {})
    with pytest.raises(sa.AssistantModeError) as caught:
        sa.resolve_assistant_mode(**kwargs)
    assert caught.value.code == code
    assert isinstance(caught.value, ConfigurationError)  # `jarvis.app.main` : une ligne sur stderr, sortie 2


def test_an_env_url_alone_never_switches_the_brain() -> None:
    assert sa.resolve_assistant_mode(environ={sa.SYMPHONIA_URL_ENV: "https://host"}).mode is sa.AssistantMode.LOCAL


# ---------------------------------------------------------------------- lien, cookie, secrets


def test_the_login_token_is_redeemed_on_the_configured_origin_only() -> None:
    config = sa.resolve_assistant_mode(cli_mode="symphonia-assistant", cli_url="https://symphonia.example.com",
                                       environ={})
    link = f"http://127.0.0.1:8000/api/auth/launcher-link?token={TOKEN}"
    assert sa.redemption_url(config, link) == f"https://symphonia.example.com/api/auth/launcher-link?token={TOKEN}"
    assert sa.login_link_token(TOKEN) == TOKEN
    assert sa.login_link_inbox(Path("/rt")) == Path("/rt") / "symphonia-login-link"


@pytest.mark.parametrize("value", ["", "short", "http://host/api/auth/launcher-link", "x" * 300,
                                   f"http://host/x?token={TOKEN}&token={TOKEN}"])
def test_malformed_links_are_refused_without_echoing_them(value: str) -> None:
    with pytest.raises(sa.WireError) as caught:
        sa.login_link_token(value)
    assert caught.value.code == "login_link_malformed"
    assert TOKEN not in str(caught.value)


def test_the_session_cookie_is_kept_as_received_and_never_shown() -> None:
    header = f"symphonia_session_18741={TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=43199"
    cookie = sa.parse_session_cookie(header, now=NOW)
    assert cookie.name == "symphonia_session_18741" and cookie.header_value() == f"symphonia_session_18741={TOKEN}"
    assert (cookie.expires_at - NOW).total_seconds() == 43199
    assert TOKEN not in repr(cookie)
    assert not cookie.expired(NOW) and cookie.expired(cookie.expires_at)
    for bad in (f"other={TOKEN}; Max-Age=10", f"symphonia_session_1={TOKEN}; Path=/",
                f"symphonia_session_1={TOKEN}; Max-Age=0", "symphonia_session_1=short; Max-Age=10"):
        with pytest.raises(sa.WireError) as caught:
            sa.parse_session_cookie(bad, now=NOW)
        assert TOKEN not in str(caught.value)


def test_jarvis_fixtures_carry_no_credential() -> None:
    for path in sorted(FIXTURES.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert "token=" not in text and "symphonia_session_" not in text, path.name


# ---------------------------------------------------------------------- erreurs et reprise


@pytest.mark.parametrize(("name", "status", "code"), [
    ("refusal_protocol_unsupported.json", 400, "maestro_protocol_unsupported"),
    ("refusal_session_not_found.json", 404, "maestro_session_not_found"),
    ("refusal_session_expired.json", 410, "maestro_session_expired"),
    ("refusal_manifest_invalid.json", 400, "maestro_manifest_invalid"),
    ("refusal_auth_required.json", 401, "auth_required"),
    ("refusal_turn_not_found.json", 404, "turn_not_found"),
])
def test_the_error_rule_reads_both_shapes(name: str, status: int, code: str) -> None:
    refusal = sa.refusal_from_payload(status, load(name))
    assert refusal.code == code and refusal.message


@pytest.mark.parametrize(("refusal", "expected"), [
    (sa.Refusal(401, "auth_required"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.AUTH_REQUIRED)),
    (sa.Refusal(401, "login_link_invalid"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.AUTH_REQUIRED)),
    (sa.Refusal(401, "session_expired"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.SESSION_EXPIRED)),
    (sa.Refusal(403, "forbidden", reason="unclassified_route"),
     (sa.RefusalReaction.DEGRADE, sa.DegradedReason.PROTOCOL_MISMATCH)),
    (sa.Refusal(403, "forbidden"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.ACCESS_REFUSED)),
    (sa.Refusal(403, "request_forbidden_origin", reason="host"),
     (sa.RefusalReaction.DEGRADE, sa.DegradedReason.ACCESS_REFUSED)),
    (sa.Refusal(400, "maestro_protocol_unsupported"),
     (sa.RefusalReaction.DEGRADE, sa.DegradedReason.PROTOCOL_MISMATCH)),
    (sa.Refusal(503, "maestro_pa_unavailable"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.PA_UNAVAILABLE)),
    (sa.Refusal(503, "conversation_central_required"),
     (sa.RefusalReaction.DEGRADE, sa.DegradedReason.PA_UNAVAILABLE)),
    (sa.Refusal(404, "maestro_session_not_found"), (sa.RefusalReaction.REREGISTER, None)),
    (sa.Refusal(410, "maestro_session_expired"), (sa.RefusalReaction.REREGISTER, None)),
    (sa.Refusal(404, "turn_not_found"), (sa.RefusalReaction.TURN_LOST, None)),
    (sa.Refusal(409, "maestro_action_already_settled"), (sa.RefusalReaction.IGNORE, None)),
    (sa.Refusal(502, "http_502"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.SYMPHONIA_UNREACHABLE)),
    (sa.Refusal(500, "internal_error"), (sa.RefusalReaction.DEGRADE, sa.DegradedReason.SYMPHONIA_ERROR)),
])
def test_every_refusal_has_one_reaction(refusal: sa.Refusal, expected: tuple) -> None:
    assert sa.classify_refusal(refusal) == expected


def test_a_non_json_failure_gets_a_status_code() -> None:
    assert sa.refusal_from_payload(502, "<html>Bad Gateway</html>").code == "http_502"


def test_every_degraded_reason_has_a_policy_a_message_and_a_turn_class() -> None:
    for reason in sa.DegradedReason:
        assert reason in sa.RETRY_POLICY and sa.DEGRADED_MESSAGES[reason]
        failure = sa.NOT_READY_FAILURE[reason]
        assert failure.value.startswith("symphonia_") and sa.failure_speech(failure) == sa.DEGRADED_MESSAGES[reason]
    for failure in sa.TurnFailure:
        assert sa.failure_speech(failure)


def test_backoff_steps_cap_and_jitter() -> None:
    delays = [sa.backoff_delay(attempt, sa.RetryPolicy.BACKOFF) for attempt in range(1, 9)]
    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]
    assert sa.backoff_delay(3, sa.RetryPolicy.BACKOFF, jitter=1.0) == pytest.approx(4.8)
    assert sa.backoff_delay(1, sa.RetryPolicy.SLOW) == sa.SLOW_RETRY_S
    assert sa.backoff_delay(7, sa.RetryPolicy.CREDENTIAL) == sa.CREDENTIAL_CHECK_S
    with pytest.raises(ValueError):
        sa.backoff_delay(0, sa.RetryPolicy.BACKOFF)
    with pytest.raises(ValueError):
        sa.backoff_delay(1, sa.RetryPolicy.BACKOFF, jitter=2.0)


def test_client_request_id_is_namespaced_and_bounded() -> None:
    assert sa.client_request_id("3f0d") == "jarvis:3f0d"
    with pytest.raises(sa.WireError):
        sa.client_request_id("")
    with pytest.raises(sa.WireError):
        sa.client_request_id("x" * 300)


# ---------------------------------------------------------------------- accueil de lancement (C2, Slice 03 mhw)


def test_the_greeting_fixture_round_trips_byte_for_byte_and_is_what_jarvis_builds() -> None:
    """C2 : la fixture partagée avec Symphonia (écrite par S0, jamais modifiée ici) ressort à l'octet près."""

    raw = (FIXTURES / "turn_dispatch_greeting_request.json").read_text(encoding="utf-8")
    payload = json.loads(raw)
    dispatch = sa.TurnDispatch.from_payload(payload)
    assert json.dumps(dispatch.to_payload(), ensure_ascii=False, indent=2) + "\n" == raw
    assert list(dispatch.to_payload()) == ["kind", "message", "client_request_id", "maestro_session_id"]
    assert dispatch.is_greeting and dispatch.message == ""
    built = sa.TurnDispatch.for_greeting("jvl_5c2e8a1f9b3d4e70", payload["maestro_session_id"])
    assert built == dispatch and built.to_payload() == payload
    # Le tour d'avant ne gagne aucun champ : la fixture sans `kind` reste à l'octet.
    plain = (FIXTURES / "turn_dispatch_request.json").read_text(encoding="utf-8")
    assert json.dumps(sa.TurnDispatch.from_payload(json.loads(plain)).to_payload(), ensure_ascii=False,
                      indent=2) + "\n" == plain
    explicit = {"kind": "message", **load("turn_dispatch_request.json")}
    assert sa.TurnDispatch.from_payload(explicit).to_payload() == explicit


GREETING_REFUSALS = [
    ("greeting with words", {"message": "Bonjour"}, "greeting_message_not_empty"),
    ("unknown kind", {"kind": "farewell"}, "turn_kind_unknown"),
    ("greeting without the launch key", {"client_request_id": "jarvis:corr-1"}, "maestro_wire_invalid"),
    ("greeting with a malformed launch id", {"client_request_id": "jarvis:greeting:jvl_XYZ"}, "maestro_wire_invalid"),
    ("message kind without words", {"kind": "message", "message": " "}, "maestro_wire_invalid"),
    ("greeting without a Maestro session", {"maestro_session_id": KeyError}, "maestro_wire_invalid"),
]


@pytest.mark.parametrize(("label", "changes", "code"), GREETING_REFUSALS, ids=[row[0] for row in GREETING_REFUSALS])
def test_malformed_greetings_are_refused_with_a_code(label: str, changes: dict, code: str) -> None:
    del label
    payload = load("turn_dispatch_greeting_request.json")
    for key, value in changes.items():
        if value is KeyError:
            del payload[key]
        else:
            payload[key] = value
    with pytest.raises(sa.WireError) as refused:
        sa.TurnDispatch.from_payload(payload)
    assert refused.value.code == code


def test_launch_ids_and_greeting_correlations() -> None:
    launch_id = sa.new_launch_id()
    assert sa.parse_launch_id(launch_id) == launch_id and launch_id.startswith("jvl_") and len(launch_id) == 20
    assert sa.new_launch_id() != launch_id
    correlation = sa.greeting_correlation_id(launch_id)
    assert correlation == f"greeting:{launch_id}" and sa.greeting_launch_id(correlation) == launch_id
    assert sa.client_request_id(correlation) == f"jarvis:greeting:{launch_id}"
    for other in ("corr-1", "chat:3f0d", "greeting:", "greeting:jvl_5C2E8A1F9B3D4E70", f"greeting:{launch_id}x", None):
        assert sa.greeting_launch_id(other) is None
    for bad in ("", "jvl_123", "jvi_5c2e8a1f9b3d4e70", " jvl_5c2e8a1f9b3d4e70", 7):
        with pytest.raises(sa.WireError) as refused:
            sa.parse_launch_id(bad)
        assert refused.value.code == "launch_id_invalid" and "jvl_5c2e" not in str(refused.value)
