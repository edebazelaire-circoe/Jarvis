"""`launch` en mode assistant Symphonia : le contrat Desktop (`docs/symphonia-assistant-mode.md` § 9, Slice 05).

Prouvé ici avec les doubles du lanceur (`test_product_launcher.py`) : résolution du mode (refus → 2), admission d'un
checkout de développement en mode assistant seulement, mode explicite transmis à chaque enfant sans le lien de
connexion, boîte de dépôt du lien (écriture 0600, source effacée, jamais copiée ailleurs), instance unique (même mode
→ page rouverte, 0 ; autre mode → 4 ; `launcher.json` illisible → 0), `ports_in_use` → 3, `launcher.json` v2 (`phase`,
`assistant` relu de Core, `assistant_mode`) et sa copie `--state-file`, codes 1 et 130, dernière ligne de stderr
`jarvis-launch: <code>: <message>`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest

from jarvis.domain.symphonia_assistant import AssistantMode, AssistantModeConfig
from jarvis.installation import Installation, InstallMode
from jarvis.runtime import product_launcher as L
from tests.unit.test_product_launcher import events, launcher

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "symphonia_assistant"
ORIGIN = "http://127.0.0.1:8000"
TOKEN = "Abcdefghijklmnopqrstuvwxyz012345"
LINK = f"http://127.0.0.1:8000/api/auth/launcher-link?token={TOKEN}"
SYMPHONIA = AssistantModeConfig(AssistantMode.SYMPHONIA, ORIGIN, "cli")


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"assistant_status_{name}.json").read_text(encoding="utf-8"))


def last_stderr_line(capsys) -> str:
    return capsys.readouterr().err.strip().splitlines()[-1]


@pytest.fixture
def dev_checkout(tmp_path, monkeypatch):
    """Un checkout de développement (aucun marqueur) avec sa propre racine runtime, comme Desktop en développement."""

    monkeypatch.setattr(L.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(L, "detect_installation", lambda environ=None: Installation(InstallMode.DEVELOPMENT, tmp_path))
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("JARVIS_DATA_ROOT", str(tmp_path / "data"))
    for name in ("JARVIS_ASSISTANT_MODE", "JARVIS_SYMPHONIA_URL", "JARVIS_SYMPHONIA_LOGIN_LINK",
                 "JARVIS_SYMPHONIA_LOGIN_LINK_FILE"):
        monkeypatch.delenv(name, raising=False)
    return runtime


class Started:
    """Remplace `Launcher` : ce que `main` aurait démarré."""

    def __init__(self) -> None:
        self.plans: list[L.LaunchPlan] = []

    def __call__(self, plan, **kwargs):  # noqa: ANN003
        self.plans.append(plan)
        return self

    def run(self) -> int:
        return 0


def run_main(runtime: Path, *, environ=None, mode="symphonia-assistant", url=ORIGIN, state_file=None, busy=False):
    started, opened, notices = Started(), [], []
    env = {"JARVIS_RUNTIME_DIR": str(runtime), "JARVIS_UI_PORT": "40654", **(environ or {})}
    code = L.main(notify=lambda title, text: notices.append(text), environ=env, cli_mode=mode, cli_url=url,
                  state_file=state_file, open_url=opened.append, port_probe=lambda host, port: busy,
                  launcher_factory=started)
    return code, started, opened, notices


# ---------------------------------------------------------------------- mode, admission, environnement des enfants


def test_a_development_checkout_is_admitted_in_assistant_mode_with_the_mode_given_to_every_child(dev_checkout):
    code, started, _opened, _notices = run_main(dev_checkout, environ={"JARVIS_SYMPHONIA_LOGIN_LINK": LINK})
    assert code == 0 and len(started.plans) == 1
    plan = started.plans[0]
    assert plan.assistant == SYMPHONIA
    assert plan.env["JARVIS_ASSISTANT_MODE"] == "symphonia" and plan.env["JARVIS_SYMPHONIA_URL"] == ORIGIN
    assert "JARVIS_SYMPHONIA_LOGIN_LINK" not in plan.env and "JARVIS_SYMPHONIA_LOGIN_LINK_FILE" not in plan.env
    start = next(row for row in events(dev_checkout.parent) if row["kind"] == "start")
    assert start["data"]["assistant_mode"] == "symphonia" and start["data"]["symphonia_origin"] == ORIGIN


def test_local_mode_keeps_refusing_a_development_checkout_with_its_old_exit_code(dev_checkout, capsys):
    code, started, *_ = run_main(dev_checkout, mode=None, url=None)
    assert code == 1 and started.plans == []
    assert last_stderr_line(capsys).startswith("jarvis-launch: not_installed_product: ")


@pytest.mark.parametrize("mode, url, environ, error", [
    ("symphonia-assistant", None, {}, "symphonia_url_missing"),
    ("symphonia-assistant", "http://10.1.2.3:8000", {}, "symphonia_url_insecure"),
    ("symphonia-assistant", "https://symphonia.example.com/app", {}, "symphonia_url_invalid"),
    (None, ORIGIN, {}, "symphonia_url_without_mode"),
    (None, None, {"JARVIS_ASSISTANT_MODE": "maestro"}, "assistant_mode_invalid"),
])
def test_a_refused_configuration_exits_2_with_its_code_on_the_last_stderr_line(dev_checkout, capsys, mode, url, environ,
                                                                                error):
    code, started, _opened, notices = run_main(dev_checkout, mode=mode, url=url, environ=environ)
    assert code == L.EXIT_REFUSED == 2 and started.plans == []
    line = last_stderr_line(capsys)
    assert line.startswith(f"jarvis-launch: {error}: ") and "\n" not in line
    assert notices  # vu aussi (boîte de dialogue ou stderr selon JARVIS_LAUNCHER_NOTIFY)


# ---------------------------------------------------------------------- lien de connexion (§ 2, § 9.2 point 3)


def test_the_login_link_file_is_moved_into_the_inbox_and_never_left_behind(dev_checkout, tmp_path):
    source = tmp_path / "link.txt"
    source.write_text(LINK + "\n", encoding="utf-8")
    code, started, *_ = run_main(dev_checkout, environ={"JARVIS_SYMPHONIA_LOGIN_LINK_FILE": str(source)})
    assert code == 0
    inbox = dev_checkout / "symphonia-login-link"
    assert inbox.read_text(encoding="utf-8").strip() == LINK
    if os.name != "nt":
        assert stat.S_IMODE(inbox.stat().st_mode) == 0o600
    assert not source.exists()  # la source est effacée : jamais copié ailleurs
    log = (dev_checkout / "logs" / "launcher.log").read_text(encoding="utf-8")
    assert TOKEN not in log and str(source) not in log  # ni le lien ni le chemin du fichier au journal
    assert not list(dev_checkout.glob("symphonia-login-link.*.tmp"))


@pytest.mark.parametrize("environ, error", [
    ({"JARVIS_SYMPHONIA_LOGIN_LINK": "https://evil.example/?token=short"}, "login_link_malformed"),
    ({"JARVIS_SYMPHONIA_LOGIN_LINK_FILE": "/nonexistent/link.txt"}, "login_link_unreadable"),
])
def test_a_bad_login_link_is_refused_before_anything_starts(dev_checkout, capsys, environ, error):
    code, started, *_ = run_main(dev_checkout, environ=environ)
    assert code == 2 and started.plans == []
    line = last_stderr_line(capsys)
    assert line.startswith(f"jarvis-launch: {error}: ") and "short" not in line and "/nonexistent" not in line
    assert not (dev_checkout / "symphonia-login-link").exists()


# ---------------------------------------------------------------------- instance unique et focus (§ 9.2 point 4)


def _hold(runtime: Path, state: dict | None):
    runtime.mkdir(parents=True, exist_ok=True)
    lock = L.InstanceLock(runtime / L.LOCK_FILE)
    assert lock.acquire()
    if state is not None:
        (runtime / L.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    return lock


def _state(mode: str, origin: str | None, *, version: int = 2) -> dict:
    return {"schema": L.STATE_SCHEMA, "schema_version": version, "ui_url": "http://127.0.0.1:40654/", "pid": 1,
            **({"assistant_mode": {"mode": mode, "symphonia_origin": origin}, "phase": "running",
                "assistant": fixture("ready")} if version == 2 else {})}


def test_a_second_invocation_in_the_same_mode_reopens_the_page_renews_the_link_and_exits_0(dev_checkout):
    lock = _hold(dev_checkout, _state("symphonia", ORIGIN))
    try:
        code, started, opened, _ = run_main(dev_checkout, environ={"JARVIS_SYMPHONIA_LOGIN_LINK": LINK,
                                                                   "JARVIS_OPEN_BROWSER": "1"})
    finally:
        lock.release()
    assert code == 0 and started.plans == [] and opened == ["http://127.0.0.1:40654/"]
    assert (dev_checkout / "symphonia-login-link").read_text(encoding="utf-8").strip() == LINK  # Core la consommera
    row = next(row for row in events(dev_checkout.parent) if row["kind"] == "already_running")
    assert row["data"]["login_link_renewed"] is True


@pytest.mark.parametrize("state", [_state("local", None), _state("symphonia", "https://other.example.com"),
                                   _state("local", None, version=1)])
def test_an_instance_in_another_mode_or_origin_exits_4_and_withdraws_the_link(dev_checkout, capsys, state):
    lock = _hold(dev_checkout, state)
    try:
        code, started, opened, _ = run_main(dev_checkout, environ={"JARVIS_SYMPHONIA_LOGIN_LINK": LINK})
    finally:
        lock.release()
    assert code == L.EXIT_OTHER_MODE == 4 and started.plans == [] and opened == []
    assert last_stderr_line(capsys).startswith("jarvis-launch: already_running_other_mode: ")
    assert not (dev_checkout / "symphonia-login-link").exists()


def test_an_instance_still_starting_without_a_readable_state_counts_as_already_open(dev_checkout):
    lock = _hold(dev_checkout, None)
    try:
        code, started, *_ = run_main(dev_checkout)
    finally:
        lock.release()
    assert code == 0 and started.plans == []


def test_a_core_already_listening_outside_the_launcher_exits_3(dev_checkout, capsys):
    code, started, *_ = run_main(dev_checkout, environ={"JARVIS_SYMPHONIA_LOGIN_LINK": LINK}, busy=True)
    assert code == L.EXIT_PORTS_IN_USE == 3 and started.plans == []
    assert last_stderr_line(capsys).startswith("jarvis-launch: ports_in_use: ")
    assert not (dev_checkout / "symphonia-login-link").exists()
    after = L.InstanceLock(dev_checkout / L.LOCK_FILE)
    assert after.acquire()  # le verrou a été rendu
    after.release()


def test_busy_ports_names_core_and_the_page():
    plan = L.LaunchPlan(python="py", runtime_root=Path("."), core_url="http://127.77.0.1:17653", ui_url="http://127.0.0.1:17654/",
                        token_file=Path("t"), roles=[], env={})
    assert L.busy_ports(plan, lambda host, port: port == 17653) == ["core 127.77.0.1:17653"]
    assert L.busy_ports(plan, lambda host, port: False) == []


# ---------------------------------------------------------------------- launcher.json v2 et --state-file (§ 9.4)


def assistant_launcher(tmp_path, bodies, *, state_file=None, stop_after=6.0):
    instance, spawned, notices, opened = launcher(
        tmp_path, stop_after=stop_after, voice=False,
        probe=lambda url, headers=None: (True, bodies[0] if "/v1/health" in url else b"{}"))
    instance.plan.assistant = SYMPHONIA
    instance.plan.state_file = state_file
    instance.assistant_block = None
    return instance, spawned


def test_the_state_says_its_phase_and_relays_cores_assistant_block_to_the_state_file(tmp_path):
    bodies = [json.dumps({"ready": True, "assistant": fixture("ready")}).encode()]
    state_file = tmp_path / "desktop" / "jarvis-state.json"
    instance, _spawned = assistant_launcher(tmp_path, bodies, state_file=state_file)
    seen: list[dict] = []
    original = instance.write_state

    def capture():
        original()
        seen.append(json.loads(instance.state_path.read_text(encoding="utf-8")))
        assert json.loads(state_file.read_text(encoding="utf-8")) == seen[-1]  # copie conforme

    instance.write_state = capture
    original_sleep = instance.sleep

    def sleep(seconds):
        if len(seen) >= 2 and bodies[0] != b"degraded":
            bodies[0] = json.dumps({"assistant": fixture("degraded")}).encode()
        original_sleep(seconds)

    instance.sleep = sleep
    assert instance.run() == 0
    assert seen[0]["schema_version"] == 2 and seen[0]["phase"] == "starting" and seen[0]["assistant"] is None
    assert seen[0]["assistant_mode"] == {"mode": "symphonia", "symphonia_origin": ORIGIN}
    running = next(state for state in seen if state["phase"] == "running")
    assert running["assistant"] == fixture("ready")
    assert any(state["assistant"] == fixture("degraded") for state in seen)  # relu par la veille (≤ 2 s)
    assert seen[-1]["phase"] == "stopping"
    assert not instance.state_path.exists() and not state_file.exists()  # effacés à l'arrêt


def test_local_mode_publishes_the_local_block_without_reading_it(tmp_path):
    reads = []
    instance, *_ = launcher(tmp_path, stop_after=3.0, voice=False,
                            probe=lambda url, headers=None: (reads.append(url), (True, b"{}"))[1])
    instance.write_state()
    state = json.loads(instance.state_path.read_text(encoding="utf-8"))
    assert state["assistant"] == {"mode": "local"} and state["assistant_mode"] == {"mode": "local",
                                                                                     "symphonia_origin": None}
    instance.refresh_assistant(force=True)
    assert reads == []


def test_an_unwritable_state_file_fails_the_launch_with_exit_1(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    instance, spawned = assistant_launcher(tmp_path, [b"{}"], state_file=blocker / "state.json")
    assert instance.run() == 1 and spawned == []
    assert last_stderr_line(capsys).startswith("jarvis-launch: state_file_unwritable: ")


def test_a_failed_start_ends_stderr_with_its_code(tmp_path, capsys):
    instance, *_ = launcher(tmp_path, probe=lambda url, headers=None: (False, "refused"), voice=False)
    assert instance.run() == 1
    assert last_stderr_line(capsys).startswith("jarvis-launch: start_timeout: ")


def test_ctrl_c_exits_130_with_its_line(tmp_path, capsys):
    instance, *_ = launcher(tmp_path, voice=False)

    def interrupt():
        raise KeyboardInterrupt

    instance.watch = interrupt
    assert instance.run() == 130
    assert last_stderr_line(capsys) == "jarvis-launch: interrupted: Arrêt par Ctrl+C"


def test_the_inbox_is_cleared_when_the_instance_stops(tmp_path):
    instance, _spawned = assistant_launcher(tmp_path, [json.dumps({"assistant": fixture("ready")}).encode()], stop_after=2.0)
    inbox = instance.plan.runtime_root / "symphonia-login-link"
    inbox.write_text(LINK, encoding="utf-8")
    assert instance.run() == 0
    assert not inbox.exists()
