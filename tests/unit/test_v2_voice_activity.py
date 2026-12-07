from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from jarvis.domain.v2 import AddressingDecision
from jarvis.runtime.realtime_audio import ConservativeAddressingClassifier
from jarvis.runtime.voice_v2 import UsefulActivityTracker


class FakeClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 9, 2, 8, 0, tzinfo=timezone.utc)
    def now(self): return self.value
    async def sleep(self, seconds): self.value += timedelta(seconds=seconds)
    def advance(self, seconds): self.value += timedelta(seconds=seconds)


def test_ambient_noise_does_not_extend_active_session():
    clock = FakeClock()
    tracker = UsefulActivityTracker(timeout_s=10, clock=clock)
    clock.advance(8)
    tracker.reset(AddressingDecision.AMBIENT)
    clock.advance(3)
    assert tracker.expired() is True


def test_a_routed_uncertain_turn_does_not_extend_the_active_session():
    """Décision 44 : router vers le cerveau n'est pas réarmer le minuteur.

    Un tour `UNCERTAIN` part désormais au cerveau en mode continu, mais il ne
    vaut toujours pas activité utile : seul un tour adressé — ou un signe de vie
    du cerveau (Décision 32) — rend du temps à la session. Sans cette
    séparation, une conversation de fond assez longue tiendrait la session
    ouverte indéfiniment, ce que la Décision 10 interdit.
    """
    clock = FakeClock()
    tracker = UsefulActivityTracker(timeout_s=10, clock=clock)
    clock.advance(8)
    tracker.reset(AddressingDecision.UNCERTAIN)
    clock.advance(3)
    assert tracker.expired() is True


def test_addressed_followup_resets_useful_timer():
    clock = FakeClock()
    tracker = UsefulActivityTracker(timeout_s=10, clock=clock)
    clock.advance(8)
    tracker.reset(AddressingDecision.ADDRESSED)
    clock.advance(3)
    assert tracker.expired() is False


def test_a_zero_timeout_never_expires():
    """`0` veut dire « jamais » : seule une action explicite rend la main."""
    clock = FakeClock()
    tracker = UsefulActivityTracker(timeout_s=0, clock=clock)
    assert tracker.expired() is False
    clock.advance(24 * 3600)
    tracker.reset(AddressingDecision.AMBIENT)
    assert tracker.expired() is False


def test_contextual_addressing_is_conservative():
    classifier = ConservativeAddressingClassifier()
    assert classifier.classify("Jarvis donne-moi l'heure", active=False) is AddressingDecision.ADDRESSED
    assert classifier.classify("une longue conversation ambiante entre plusieurs personnes qui ne concerne pas du tout l'assistant", active=True) is AddressingDecision.UNCERTAIN
    assert classifier.classify("Et demain ?", active=True) is AddressingDecision.ADDRESSED


def test_a_real_request_without_wake_prefix_is_classified_uncertain():
    """Le défaut à l'origine de la Décision 44, énoncé sur de vraies phrases.

    Ces deux demandes sont on ne peut plus adressées, mais dépassent huit mots
    sans commencer par « jarvis » ni finir par « ? » : le classifieur rend
    `UNCERTAIN`. C'est pour cela que la surface ne peut pas être l'arbitre de
    l'intention en mode continu — elle jetait ces tours-là en silence.
    """
    classifier = ConservativeAddressingClassifier()
    assert classifier.classify(
        "Regarde dans mon Drive le fichier des comptes de janvier et donne moi le total", active=True
    ) is AddressingDecision.UNCERTAIN
    assert classifier.classify(
        "Peux tu me preparer un resume de tous les mails recus hier matin s il te plait", active=True
    ) is AddressingDecision.UNCERTAIN


def test_jarvis_mute_is_classified_addressed_so_it_never_becomes_uncertain():
    """Garde de conception : le routage `UNCERTAIN` ne peut pas avaler un mute.

    « Jarvis mute » est reconnu **après** le garde d'adressage, donc la commande
    ne survit que si elle est classée `ADDRESSED`. Elle l'est par construction —
    toute phrase commençant par « jarvis » l'est, session active ou non — et ce
    test le fige : si le classifieur changeait, le mute partirait au cerveau au
    lieu de couper la voix.
    """
    classifier = ConservativeAddressingClassifier()
    for text in ("Jarvis mute", "jarvis, mute", "JARVIS MUTE"):
        assert classifier.classify(text, active=True) is AddressingDecision.ADDRESSED
        assert classifier.classify(text, active=False) is AddressingDecision.ADDRESSED


class _StubBridge:
    def __init__(self, tool_in_flight: bool) -> None:
        self.tool_in_flight = tool_in_flight


class _RecordingJournal:
    def __init__(self) -> None:
        self.kinds: list[str] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        del message, level, data
        self.kinds.append(kind)


def _expired_runtime(*, tool_in_flight: bool, timeout_s: float = 10, journal=None):  # noqa: ANN001
    """Un runtime ACTIVE dont le délai d'inactivité vient d'expirer."""
    from jarvis.domain.v2 import VoiceLifecycleState
    from jarvis.runtime.voice_v2 import PersistentVoiceRuntime

    clock = FakeClock()
    runtime = PersistentVoiceRuntime(
        wakeword=None,  # type: ignore[arg-type]
        core=None,  # type: ignore[arg-type]
        realtime_factory=None,  # type: ignore[arg-type]
        active_timeout_s=timeout_s,
        clock=clock,
        journal=journal,
    )
    runtime.runtime.state = VoiceLifecycleState.ACTIVE
    runtime._bridge = _StubBridge(tool_in_flight)
    clock.advance(30)
    return runtime, clock


async def test_the_inactivity_timeout_never_cuts_a_running_tool():
    """L'incident du 8 septembre à 15:48:17 : Claude travaillait encore — la
    console le montrait — quand les 90 s de délai d'inactivité ont rendu la
    main. Sans un mot, sans vocal, et le résultat n'avait plus où revenir."""
    runtime, clock = _expired_runtime(tool_in_flight=True)

    assert await runtime.check_timeout() is False
    # Le compteur est reparti : la session tient tant que l'outil travaille.
    clock.advance(5)
    assert runtime.activity.expired() is False


async def test_the_inactivity_timeout_still_ends_an_idle_session():
    """Le garde-fou ne doit pas devenir une session éternelle."""
    runtime, _ = _expired_runtime(tool_in_flight=False)
    from jarvis.domain.voice_frontend import VoiceStopReason
    muted: list[VoiceStopReason] = []

    async def fake_mute(reason: VoiceStopReason) -> None:
        muted.append(reason)

    runtime.mute = fake_mute  # type: ignore[method-assign]

    assert await runtime.check_timeout() is True
    assert muted == [VoiceStopReason.IDLE]


async def test_the_inactivity_timeout_never_closes_the_session_while_the_user_speaks():
    """Retour du 4 décembre 2026 : « il passe en mode sommeil pendant que je parle ».

    Tant que le bridge capte la voix de l'utilisateur (orbe vert), le délai
    repart de zéro, quelle que soit l'architecture ; il ne court qu'une fois
    l'utilisateur tu.
    """
    runtime, clock = _expired_runtime(tool_in_flight=False)
    muted: list[object] = []

    async def fake_mute(reason) -> None:  # noqa: ANN001
        muted.append(reason)

    runtime.mute = fake_mute  # type: ignore[method-assign]
    runtime._bridge.user_voice_holds_session = True
    await runtime.user_voice(True)

    assert await runtime.check_timeout() is False
    clock.advance(9)
    assert await runtime.check_timeout() is False
    assert muted == []

    await runtime.user_voice(False)
    clock.advance(11)
    assert await runtime.check_timeout() is True
    assert len(muted) == 1


async def test_a_voice_outside_the_conversation_does_not_hold_the_session():
    """Décision 10 : le bavardage de la pièce, hors conversation engagée, ne garde pas la séance ouverte."""
    runtime, _ = _expired_runtime(tool_in_flight=False)
    muted: list[object] = []

    async def fake_mute(reason) -> None:  # noqa: ANN001
        muted.append(reason)

    runtime.mute = fake_mute  # type: ignore[method-assign]
    runtime._bridge.user_voice_holds_session = False
    await runtime.user_voice(True)

    assert await runtime.check_timeout() is True
    assert len(muted) == 1


@pytest.mark.parametrize("tool_in_flight", [False, True])
async def test_a_zero_timeout_never_mutes_nor_reports_a_deferral(tool_in_flight):
    """Délai à 0 : la boucle de supervision interroge chaque seconde, et rien
    ne doit en sortir — ni mute, ni un `voice.timeout_deferred` par tic."""
    journal = _RecordingJournal()
    runtime, clock = _expired_runtime(tool_in_flight=tool_in_flight, timeout_s=0, journal=journal)
    muted: list[int] = []

    async def fake_mute() -> None:
        muted.append(1)

    runtime.mute = fake_mute  # type: ignore[method-assign]

    for _ in range(3):
        clock.advance(3600)
        assert await runtime.check_timeout() is False
    assert muted == []
    assert "voice.timeout" not in journal.kinds
    assert "voice.timeout_deferred" not in journal.kinds


# --------------------------------------------------------------------------
# Maestro : un minuteur de veille depuis le dernier mot (cartes du 7 décembre 2026)


async def test_the_sleep_timer_is_suspended_while_jarvis_speaks():
    """« Pendant que Maestro parle, le minuteur est suspendu ; il ne redémarre qu'à la fin de sa réponse. »

    Une longue réponse ne fait pas expirer la séance sous la voix de Maestro, et
    le délai repart de la fin de sa parole, jamais de son début.
    """
    runtime, clock = _expired_runtime(tool_in_flight=False)
    muted: list[object] = []

    async def fake_mute(reason) -> None:  # noqa: ANN001
        muted.append(reason)

    runtime.mute = fake_mute  # type: ignore[method-assign]
    runtime._bridge.output_live = True
    assert await runtime.check_timeout() is False
    clock.advance(25)  # vingt-cinq secondes de parole, au-delà du délai de 10 s
    assert await runtime.check_timeout() is False
    assert muted == []

    runtime._bridge.output_live = False  # fin de la réponse
    clock.advance(9)
    assert await runtime.check_timeout() is False
    clock.advance(2)
    assert await runtime.check_timeout() is True
    assert len(muted) == 1


class _RecordingSignals:
    def __init__(self) -> None:
        self.states: list[str] = []

    def state(self, value: str) -> None:
        self.states.append(value)


def _maestro_runtime(*, visible_sleep: bool = True):
    from jarvis.domain.v2 import VoiceLifecycleState
    from jarvis.runtime.voice_v2 import PersistentVoiceRuntime

    signals = _RecordingSignals()
    runtime = PersistentVoiceRuntime(
        wakeword=None,  # type: ignore[arg-type]
        core=None,  # type: ignore[arg-type]
        realtime_factory=None,  # type: ignore[arg-type]
        active_timeout_s=300,
        clock=FakeClock(),
        signals=signals,  # type: ignore[arg-type]
        visible_sleep=visible_sleep,
    )
    return runtime, signals, VoiceLifecycleState


async def test_maestro_shows_sleep_in_grey_whenever_his_name_is_needed():
    """« En veille = nettement grisé, pour voir au premier coup d'œil qu'il faut dire Maestro ; actif = bleu. »

    Au fond : gris (`sleep`), jamais la veille bleutée. Séance ouverte : bleu
    (`waiting`) tant que la fenêtre court, gris dès qu'elle retombe — sans
    attendre un évènement, au tic de supervision — et bleu de nouveau quand
    Maestro réengage (sa parole, une phrase qui le nomme).
    """
    runtime, signals, State = _maestro_runtime()
    assert signals.states[-1] == "sleep"

    runtime.runtime.state = State.ACTIVE
    runtime._bridge = _StubBridge(False)
    runtime._bridge.engaged = True
    await runtime.visual_listening()
    assert signals.states[-1] == "waiting"

    runtime._bridge.engaged = False  # la fenêtre est retombée, sans rien d'entendu
    await runtime.check_timeout()
    assert signals.states[-1] == "sleep"
    await runtime.user_voice(True)  # une voix qui ne le nomme pas ne rallume pas l'écoute
    assert signals.states[-1] == "sleep"
    await runtime.user_voice(False)

    runtime._bridge.engaged = True  # Maestro a parlé : de nouveau à l'écoute
    await runtime.check_timeout()
    assert signals.states[-1] == "waiting"

    await runtime.visual_idle()  # le bridge écarte une phrase hors fenêtre
    assert signals.states[-1] == "sleep"


async def test_outside_maestro_the_rest_looks_unchanged():
    runtime, signals, State = _maestro_runtime(visible_sleep=False)
    assert signals.states[-1] == "idle"
    runtime.runtime.state = State.ACTIVE
    runtime._bridge = _StubBridge(False)
    runtime._bridge.engaged = False
    await runtime.visual_listening()
    await runtime.check_timeout()
    await runtime.visual_idle()
    assert signals.states[-1] == "waiting"


@pytest.mark.parametrize(("stored", "env", "expected"), [
    (None, None, 300.0),            # rien de choisi : les 5 minutes de Maestro
    ("90", None, 300.0),            # le défaut local recopié par le Control Center n'est pas un choix
    ("", "90", 300.0),
    ("600", None, 600.0),           # un choix de la personne
    ("0", None, 0.0),               # « jamais » reste un choix
    (None, "120", 120.0),
    ("abc", "45", 45.0),            # illisible : la source suivante
    ("2", None, 300.0),             # hors bornes (5 s minimum)
])
def test_maestro_sleep_timer_value(stored, env, expected):  # noqa: ANN001
    from jarvis.runtime.assistant_containment import maestro_sleep_timeout

    overrides = {} if stored is None else {"active_timeout_s": stored}
    environ = {} if env is None else {"JARVIS_ACTIVE_TIMEOUT_S": env}
    assert maestro_sleep_timeout(overrides, environ) == expected
