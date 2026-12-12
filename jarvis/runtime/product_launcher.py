"""Lanceur unique du produit installé : `python -B -m jarvis launch` (Slice 07, `docs/product-install.md` › *Launcher*).

Le raccourci du menu Démarrer lance `runtime\\python\\pythonw.exe -B -m jarvis launch` : aucune console. Le lanceur :

1. vérifie l'installation (marqueur, `LOCALAPPDATA`) et crée la maison du produit (`data\\`, `runtime\\`, `config\\`,
   I-002 point 3) ; un refus est **visible** (boîte de dialogue sans console) et **durable**
   (`runtime\\logs\\launcher.log`, `errors.jsonl` ; `%TEMP%\\jarvis-launcher-error.log` quand la maison est
   introuvable : I-002 point 4) ;
2. garde **une seule instance** par utilisateur (`runtime\\launcher.lock`) : un second clic rouvre la page ;
3. démarre Core, attend `/v1/health`, puis le Control Center, attend sa page, puis la Voix (facultative) **si la
   préférence de l'utilisateur n'est pas « voix coupée » et que la clé du fournisseur vocal existe**
   (`voice_lifecycle.launch_decision`, `docs/voice-lifecycle.md`) ; sinon la Voix est *tenue* avec son code
   (`voice_off`, `voice_provider_key_missing`), publié dans `launcher.json`, au lieu de planter trois fois ; chaque
   enfant est lancé avec `-B` (aucun bytecode écrit dans le dossier du programme, `docs/windows-packaging.md`), sa
   sortie dans `runtime\\logs\\<rôle>.log`, et **contenu dans un Job Object** `KILL_ON_JOB_CLOSE` : si le lanceur
   meurt, Windows arrête tout l'arbre (MCP, Remotion, CLI) ; aucun orphelin ;
4. ouvre la page dans le navigateur (`JARVIS_OPEN_BROWSER=0` : non) ; le Control Center, lui, n'ouvre rien ;
5. veille : un enfant essentiel mort est relancé (au plus `MAX_RESTARTS` fois en `RESTART_WINDOW_S`), au-delà tout
   s'arrête et la cause est dite ; la Voix morte trop souvent est abandonnée sans emporter le reste ; la préférence
   est relue à chaque tour (`VOICE_GATE_EVERY_S`) : « voix coupée » arrête la Voix à chaud, « veille » la (re)démarre
   (et donne une nouvelle chance à une Voix abandonnée) ;
6. s'arrête proprement sur « Quitter JARVIS » (fichier `runtime\\launcher-stop.request`, écrit par
   `POST /api/product/quit`) ou Ctrl+C : Control Center et Voix d'abord, Core ensuite. Core et le Control Center
   reçoivent d'abord une DEMANDE d'arrêt (`runtime\\stop-<rôle>.request`, chemin donné par
   `JARVIS_STOP_REQUEST_FILE`, `jarvis/runtime/stop_request.py`) et sortent par leur chemin normal (la Voix aussi
   depuis la Slice 05 de presentation-edition-v1-2 : micro et séance fermés par `voice.close()`) ; passé
   `STOP_GRACE_S`, `terminate` puis le Job ferme le reste (Remotion, CLI, MCP).

`launch` sert au produit installé ; sans marqueur (checkout de développement), il refuse (`not_installed_product`)
au lieu de démarrer sur les ports et les données du JARVIS de développement — **sauf en mode assistant Symphonia**.

Mode assistant Symphonia (`--mode symphonia-assistant --symphonia-url <origine>`, contrat Desktop :
`docs/symphonia-assistant-mode.md` § 9) : le mode est résolu ici (refus → sortie 2), un checkout de développement est
admis, le lien de connexion (`JARVIS_SYMPHONIA_LOGIN_LINK[_FILE]`, jamais en argument) est déposé dans la boîte
`<runtime>/symphonia-login-link` et retiré de l'environnement des enfants, une seconde invocation dans le même mode
rouvre la page et sort en 0 (autre mode : 4), un Core déjà à l'écoute hors lanceur donne 3 (`ports_in_use`), chaque
enfant reçoit le mode explicite (`AssistantModeConfig.to_environment()`), `launcher.json` (v2 : `phase`, `assistant`,
`assistant_mode`) est recopié dans `--state-file`. Tout échec finit stderr par `jarvis-launch: <code>: <message>`.

Variables (tests, administration) : `JARVIS_LAUNCH_VOICE=0` (pas de Voix), `JARVIS_LAUNCHER_START_TIMEOUT_S`,
plus celles de Core et du Control Center, transmises telles quelles.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, TextIO
import urllib.error
import urllib.request
import webbrowser

from jarvis.domain.symphonia_assistant import (
    LAUNCH_ID_ENV, LOGIN_LINK_ENV, LOGIN_LINK_FILE_ENV, AssistantMode, AssistantModeConfig, AssistantModeError,
    WireError, login_link_inbox, login_link_token, new_launch_id, resolve_assistant_mode,
)
from jarvis.installation import Installation, InstallMode, detect_installation
from jarvis.runtime.assistant_status import LOCAL_BLOCK, assistant_block_from_health
from jarvis.runtime.stop_request import STOP_REQUEST_ENV

STATE_FILE = "launcher.json"
STOP_FILE = "launcher-stop.request"
LOCK_FILE = "launcher.lock"
LOG_DIR = "logs"
STATE_SCHEMA = "jarvis.launcher-state"
FALLBACK_LOG = "jarvis-launcher-error.log"
MAX_RESTARTS = 3
RESTART_WINDOW_S = 120.0
DEFAULT_START_TIMEOUT_S = 120.0
POLL_S = 0.5
STOP_GRACE_S = 15.0
#: Après `terminate` : délai avant `kill`.
KILL_GRACE_S = 5.0
#: Rôles qui lisent la demande d'arrêt propre (`stop_request.py`, `voice_lifecycle.run_until_released`).
GRACEFUL_ROLES = frozenset({"core", "ui", "voice"})
#: Période de relecture de la préférence de voix pendant la veille.
VOICE_GATE_EVERY_S = 1.0
#: Sorties propres (code 0) de la Voix tolérées dans `RESTART_WINDOW_S` : une Voix qui se libère sur « voix coupée »,
#: même vue trop tard par le lanceur, n'est pas un plantage (reprise QA m2) ; au-delà, elle est abandonnée quand même
#: (une Voix qui sortirait 0 en boucle ne tourne pas sans fin).
VOICE_CLEAN_EXITS_MAX = 10
CREATE_NO_WINDOW = 0x08000000
TITLE = "Maestro"
#: `launcher.json` v2 (`docs/symphonia-assistant-mode.md` § 9.4) : `phase`, `assistant` (bloc de Core), `assistant_mode`.
STATE_SCHEMA_VERSION = 2
PHASE_STARTING, PHASE_RUNNING, PHASE_STOPPING = "starting", "running", "stopping"
#: Relecture du bloc `assistant` de Core par la veille (au plus toutes les 2 s).
ASSISTANT_REFRESH_S = 2.0
#: Sonde « un Core répond déjà » (lock libre, mode assistant) : connexion TCP bornée.
PORT_PROBE_TIMEOUT_S = 0.5

#: Codes de sortie du contrat Desktop (§ 9.3).
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_PORTS_IN_USE = 3
EXIT_OTHER_MODE = 4
EXIT_INTERRUPTED = 130
#: Dernière ligne de stderr d'un échec : `jarvis-launch: <code>: <message>`.
STDERR_PREFIX = "jarvis-launch"


class LaunchError(RuntimeError):
    """Refus de démarrer : `code` stable, message en mots de produit, `detail` technique pour le journal."""

    def __init__(self, code: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def report_exit(exit_code: int, code: str, message: str) -> int:
    """Dernière ligne de stderr d'un échec (contrat Desktop § 9.3) : `jarvis-launch: <code>: <message>`, une ligne,
    sans identifiant. Rend `exit_code`. Sans stderr (`pythonw.exe`) : rien, l'avis visible et le journal restent."""

    line = f"{STDERR_PREFIX}: {code}: {' '.join(str(message).split())}"
    if sys.stderr is not None:
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # argued: a closed stderr leaves the exit code, the notice and launcher.log as the record
    return exit_code


# ---------------------------------------------------------------------- avis visibles et durables


def default_notify(title: str, text: str) -> None:
    """Sans console (`pythonw.exe`) : une boîte de dialogue Windows ; avec console : la sortie d'erreur.
    `JARVIS_LAUNCHER_NOTIFY=stderr` (tests, essais sans surveillance) : jamais de boîte de dialogue."""

    quiet = os.environ.get("JARVIS_LAUNCHER_NOTIFY", "").strip().lower() == "stderr"
    if quiet or (sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)()):
        if sys.stderr is not None:
            if quiet and hasattr(sys.stderr, "reconfigure"):
                sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # redirected console: cp1252 otherwise
            print(f"{title} : {text}", file=sys.stderr)
        return
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000)  # MB_ICONERROR | MB_TOPMOST
    elif sys.stderr is not None:
        print(f"{title} : {text}", file=sys.stderr)


class LauncherLog:
    """`runtime\\logs\\launcher.log` (une ligne JSON par événement) + `errors.jsonl` par le journal du runtime."""

    def __init__(self, path: Path, journal: Any | None = None) -> None:
        self.path = path
        self.journal = journal

    def emit(self, kind: str, message: str, *, level: str = "info", **data: Any) -> None:
        row = {"ts": utc_now(), "kind": kind, "level": level, "message": message, "data": data}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass  # intentional: the journal below (and the visible notice) still carry the event
        if self.journal is not None:
            try:
                self.journal.emit(f"launcher.{kind}", message, level=level, data=data)
            except OSError:
                pass  # intentional: launcher.log above already holds it


def fallback_log(exc: BaseException) -> Path:
    """Refus avant toute maison connue : `%TEMP%\\jarvis-launcher-error.log`."""

    path = Path(tempfile.gettempdir()) / FALLBACK_LOG
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": utc_now(), "kind": "launcher.refused", "level": "error",
                                     "message": str(exc), "exception_type": type(exc).__name__,
                                     "code": getattr(exc, "code", None)},
                                    ensure_ascii=False) + "\n")
    except OSError:
        pass  # intentional: the visible notice is the remaining channel
    return path


# ---------------------------------------------------------------------- instance unique


class InstanceLock:
    """Verrou d'une instance par maison (`msvcrt.locking`, libéré par Windows à la mort du processus)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # macOS : `flock`, libéré par le noyau à la mort du processus (tests de plateforme simulée)
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass  # intentional: closing the handle releases the lock anyway
        handle.close()


# ---------------------------------------------------------------------- enfants


@dataclass
class Role:
    name: str
    args: tuple[str, ...]
    essential: bool
    env: Mapping[str, str] = field(default_factory=dict)
    process: Any = None
    tree: Any = None
    log: TextIO | None = None
    restarts: list[float] = field(default_factory=list)
    abandoned: bool = False
    last_exit: int | None = None
    #: Voix seulement : pourquoi elle n'est pas démarrée (`voice_off`, `voice_provider_key_missing`…), sinon `None`.
    held: str | None = None
    #: Voix seulement : instants des sorties propres (code 0) dans la fenêtre, hors compteur de plantages.
    clean_exits: list[float] = field(default_factory=list)


def own_process_ref() -> str:
    """`pid:heure de création` du lanceur lui-même ; "" si l'identité est illisible (les lecteurs retombent sur le PID)."""

    from jarvis.adapters import process_tree

    try:
        return process_tree.make_process_ref(os.getpid())
    except OSError:
        return ""  # intentional: readers fall back to the pid alone (the pre-S10 behaviour, fails safe)


def launcher_alive(state: object, *, pid_alive: Callable[[int], bool],
                   ref_alive: Callable[[str], bool] | None = None) -> bool:
    """Vrai si l'état publié (`launcher.json`) désigne un lanceur VIVANT (I-009 point 2).

    Avec `process_ref`, le PID doit exister avec la même heure de création : un PID réemployé après un plantage ne
    compte plus. Un état écrit avant la Slice 10 (sans `process_ref`) ou une référence illisible retombe sur le seul
    PID : refuser à tort (« JARVIS est ouvert ») reste le défaut sûr, jamais l'inverse.
    """

    if not isinstance(state, Mapping):
        return False
    pid = state.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    ref = state.get("process_ref")
    if isinstance(ref, str) and ref:
        from jarvis.adapters import process_tree

        parsed = process_tree.parse_process_ref(ref)
        if parsed is not None and parsed[0] == pid:
            return (ref_alive or process_tree.ref_alive)(ref)
    return pid_alive(pid)


def owned_tree_factory() -> Any | None:
    """Un Job Object `KILL_ON_JOB_CLOSE` par enfant (`owned_process_tree.OwnedProcessTree`) ; macOS (Slice 08 V1.2,
    non exécuté sur un Mac) : un groupe de processus par enfant, tué entier à l'arrêt. `None` ailleurs (Linux de test)."""

    if os.name != "nt" and sys.platform != "darwin":
        return None
    from jarvis.runtime.owned_process_tree import OwnedProcessTree

    return OwnedProcessTree()


def tail(path: Path, lines: int = 12) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.strip().splitlines()[-lines:])


@dataclass
class LaunchPlan:
    """Ce que le lanceur démarre et où il le surveille (construit par `plan_from_environment`)."""

    python: str
    runtime_root: Path
    core_url: str
    ui_url: str
    token_file: Path
    roles: list[Role]
    env: dict[str, str]
    start_timeout_s: float = DEFAULT_START_TIMEOUT_S
    open_browser: bool = True
    #: Mode transmis à chaque enfant (`to_environment()`), publié dans `launcher.json` (`assistant_mode`).
    assistant: AssistantModeConfig = field(default_factory=AssistantModeConfig)
    #: `--state-file` : copie conforme de `launcher.json` (Desktop), effacée à l'arrêt.
    state_file: Path | None = None


def plan_from_environment(environ: Mapping[str, str] | None = None, *, assistant: AssistantModeConfig | None = None,
                          state_file: Path | None = None) -> LaunchPlan:
    from jarvis.v2_config import V2Settings

    env = dict(os.environ if environ is None else environ)
    settings = V2Settings.load()
    ui_port = int(env.get("JARVIS_UI_PORT") or 17654)
    mode = assistant if assistant is not None else AssistantModeConfig()
    # Le lien de connexion ne voyage jamais dans l'environnement d'un enfant : le lanceur l'a déposé dans la boîte de
    # Core (`deposit_login_link`). Le mode, lui, est toujours explicite (§ 1), y compris `local`.
    base = {key: value for key, value in env.items() if key not in (LOGIN_LINK_ENV, LOGIN_LINK_FILE_ENV)}
    # Un `launch_id` neuf par lancement, le même pour chaque enfant (§ 9.5) : la garde « un accueil du PA par
    # lancement » de Core. Celui d'une invocation de focus (§ 9.2) ne sert à rien : elle sort sans démarrer d'enfant.
    base = {**base, "PYTHONIOENCODING": "utf-8", **mode.to_environment(), LAUNCH_ID_ENV: new_launch_id()}
    roles = [Role("core", ("core",), True), Role("ui", ("control-center",), True, {"JARVIS_OPEN_BROWSER": "0"})]
    if str(env.get("JARVIS_LAUNCH_VOICE", "1")).strip().lower() not in {"0", "false", "no", "off"}:
        roles.append(Role("voice", ("voice",), False))
    try:
        timeout = float(env.get("JARVIS_LAUNCHER_START_TIMEOUT_S") or DEFAULT_START_TIMEOUT_S)
    except ValueError:
        timeout = DEFAULT_START_TIMEOUT_S
    opened = str(env.get("JARVIS_OPEN_BROWSER", "1")).strip().lower() not in {"0", "false", "no", "off"}
    return LaunchPlan(python=sys.executable, runtime_root=settings.runtime_root,
                      core_url=f"http://{settings.core_host}:{settings.core_port}",
                      ui_url=f"http://127.0.0.1:{ui_port}/", token_file=settings.token_file, roles=roles, env=base,
                      start_timeout_s=timeout if timeout > 0 else DEFAULT_START_TIMEOUT_S, open_browser=opened,
                      assistant=mode, state_file=state_file)


def default_voice_gate(runtime_root: Path, *, running: bool = False) -> Any:
    """Préférence (`control-center-settings.json`) et clé du fournisseur vocal, comme Voice les lirait.

    Voix déjà en marche : seule la préférence compte (une clé retirée n'arrête rien), la clé n'est pas relue."""

    from jarvis.environment import load_project_environment
    from jarvis.runtime import voice_lifecycle

    try:
        load_project_environment()  # une clé du .env compte, comme pour Voice (setdefault : rien n'est remplacé)
    except Exception:  # noqa: BLE001 - argued silence: the voice child reports an unreadable .env itself
        pass
    return voice_lifecycle.launch_decision(voice_lifecycle.read_settings_file(runtime_root), check_key=not running)


def http_ok(url: str, *, headers: Mapping[str, str] | None = None, timeout_s: float = 3.0) -> tuple[bool, Any]:
    request = urllib.request.Request(url, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310 - loopback only
            body = response.read(256 * 1024)
            return 200 <= response.status < 300, body
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, exc


class Launcher:
    def __init__(self, plan: LaunchPlan, *, log: LauncherLog, notify: Callable[[str, str], None] = default_notify,
                 open_url: Callable[[str], Any] = webbrowser.open, spawn: Callable[..., Any] = subprocess.Popen,
                 tree_factory: Callable[[], Any] = owned_tree_factory, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, probe: Callable[..., tuple[bool, Any]] = http_ok,
                 voice_gate: Callable[[bool], Any] | None = None) -> None:
        self.plan = plan
        self.log = log
        self.notify = notify
        self.open_url = open_url
        self.spawn = spawn
        self.tree_factory = tree_factory
        self.clock = clock
        self.sleep = sleep
        self.probe = probe
        self.stop_path = plan.runtime_root / STOP_FILE
        self.state_path = plan.runtime_root / STATE_FILE
        self.stopping = False
        self.process_ref = own_process_ref()
        self.voice_gate = voice_gate or (lambda running: default_voice_gate(plan.runtime_root, running=running))
        self._voice_checked_at = float("-inf")
        #: `launcher.json` v2 (§ 9.4). `assistant` : le bloc de Core relayé tel quel ; en mode local, `{"mode":
        #: "local"}` d'emblée ; en mode assistant, `None` tant que Core n'a pas répondu (Desktop attend `ready`).
        self.phase = PHASE_STARTING
        self.assistant_block: dict[str, Any] | None = None if plan.assistant.is_symphonia else dict(LOCAL_BLOCK)
        self._assistant_checked_at = float("-inf")
        self._state_file_written = False

    # ------------------------------------------------------------------ état publié

    def write_state(self) -> None:
        # `process_ref` (`pid:heure de création`, I-009 point 2) : un lecteur ne prend jamais un PID réemployé après un
        # plantage du lanceur pour un JARVIS ouvert (`launcher_alive`).
        mode = self.plan.assistant
        state = {"schema": STATE_SCHEMA, "schema_version": STATE_SCHEMA_VERSION, "pid": os.getpid(),
                 "process_ref": self.process_ref, "started_at": utc_now(), "ui_url": self.plan.ui_url,
                 "phase": self.phase, "assistant": self.assistant_block,
                 # Le mode CONFIGURÉ de ce lanceur (ce que ses enfants ont reçu) : une seconde invocation compare son
                 # mode à celui-ci (§ 9.2 point 4) même avant que Core ait publié son bloc.
                 "assistant_mode": {"mode": mode.mode.value, "symphonia_origin": mode.symphonia_origin},
                 "roles": {role.name: {"pid": getattr(role.process, "pid", None), "abandoned": role.abandoned,
                                       "last_exit": role.last_exit, "held": role.held,
                                       "running": role.process is not None and role.process.returncode is None}
                           for role in self.plan.roles}}
        text = json.dumps(state, indent=2) + "\n"
        temp = self.state_path.with_name(STATE_FILE + ".tmp")
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, self.state_path)
        if self.plan.state_file is not None:
            self._write_state_file(text)

    def _write_state_file(self, text: str) -> None:
        """Copie conforme dans `--state-file`, atomique. La première écriture qui échoue arrête le lancement (Desktop
        n'aurait aucun moyen de savoir que JARVIS tourne) ; une suivante est dite et n'arrête rien."""

        target = self.plan.state_file
        assert target is not None
        temp = target.with_name(target.name + ".tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, target)
        except OSError as exc:
            if not self._state_file_written:
                raise LaunchError("state_file_unwritable", "Le fichier d'état demandé (--state-file) ne peut pas être "
                                  "écrit.", f"{type(exc).__name__}: {exc}") from exc
            self.log.emit("state_file_failed", f"--state-file non mis à jour : {type(exc).__name__}", level="warning")
            return
        self._state_file_written = True

    def clear_state(self) -> None:
        paths = [self.state_path, self.stop_path]
        if self.plan.state_file is not None:
            paths.append(self.plan.state_file)
        if self.plan.assistant.is_symphonia:
            # Un lien que Core n'a pas consommé ne sert plus à rien une fois cette instance arrêtée : jamais laissé.
            paths.append(login_link_inbox(self.plan.runtime_root))
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                pass  # intentional: already gone
            except OSError as exc:
                self.log.emit("state_cleanup_failed", f"{path.name} non effacé : {exc}", level="warning")

    # ------------------------------------------------------------------ enfants

    def start_role(self, role: Role) -> None:
        log_path = self.plan.runtime_root / LOG_DIR / f"{role.name}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if role.log is not None:
            role.log.close()
        role.log = open(log_path, "a", encoding="utf-8")
        role.log.write(f"\n===== {utc_now()} lancement de {role.name} =====\n")
        role.log.flush()
        tree = self.tree_factory()
        flags = (getattr(tree, "creationflags", 0) or 0) | (CREATE_NO_WINDOW if os.name == "nt" else 0)
        argv = [self.plan.python, "-B", "-m", "jarvis", *role.args]
        env = {**self.plan.env, **role.env}
        if role.name in GRACEFUL_ROLES:
            stop_file = self.role_stop_path(role)
            stop_file.unlink(missing_ok=True)  # une demande d'un arrêt précédent ne doit jamais arrêter ce lancement
            env[STOP_REQUEST_ENV] = str(stop_file)
        try:
            # POSIX : l'isolement vient d'une session propre (`start_new_session`) ; Windows : argument jamais passé.
            session = {"start_new_session": True} if getattr(tree, "start_new_session", False) else {}
            process = self.spawn(argv, env=env, stdin=subprocess.DEVNULL, stdout=role.log,
                                 stderr=subprocess.STDOUT, creationflags=flags, **session)
        except OSError as exc:
            raise LaunchError("child_unstartable", f"Maestro n'a pas pu démarrer ({role.name}).",
                              f"{type(exc).__name__}: {exc}") from exc
        if tree is not None:
            try:
                tree.attach_and_resume(process.pid)
            except OSError as exc:
                process.kill()
                raise LaunchError("child_uncontained", f"Maestro n'a pas pu démarrer ({role.name}).",
                                  f"job object: {exc}") from exc
        role.process, role.tree = process, tree
        self.log.emit("child_started", f"{role.name} lancé", role=role.name, pid=process.pid)

    def wait_ready(self, role: Role, url: str, *, headers: Callable[[], Mapping[str, str]] | None = None) -> Any:
        """Attendre que `url` réponde 2xx ; rend le corps lu (celui de `/v1/health` porte le bloc `assistant`)."""
        deadline = self.clock() + self.plan.start_timeout_s
        started = self.clock()
        last: Any = None
        while self.clock() < deadline:
            if self.stop_requested():
                raise LaunchError("stopped_during_start", "Arrêt demandé pendant le démarrage.")
            code = role.process.poll()
            if code is not None:
                role.last_exit = code
                raise LaunchError("child_exited", self._exit_sentence(role),
                                  f"{role.name} exited with {code}: {tail(self._log_path(role), 6)}")
            ok, last = self.probe(url, headers=headers() if headers else None)
            if ok:
                self.log.emit("child_ready", f"{role.name} prêt en {self.clock() - started:.1f} s", role=role.name)
                return last
            self.sleep(POLL_S)
        raise LaunchError("start_timeout", f"Maestro n'a pas démarré en {self.plan.start_timeout_s:.0f} secondes ({role.name}).",
                          f"last probe: {last!r}"[:300])

    def _log_path(self, role: Role) -> Path:
        return self.plan.runtime_root / LOG_DIR / f"{role.name}.log"

    def _exit_sentence(self, role: Role) -> str:
        text = tail(self._log_path(role), 40)
        if "cannot bind" in text or "Errno 10048" in text or "address already in use" in text.lower():
            return ("Maestro est peut-être déjà ouvert, ou une autre application utilise son port. "
                    "Fermez-la puis relancez Maestro.")
        return f"Une partie de Maestro ({role.name}) s'est arrêtée au démarrage."

    def core_headers(self) -> dict[str, str]:
        try:
            token = self.plan.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            return {}
        return {"Authorization": f"Bearer {token}"} if token else {}

    def stop_requested(self) -> bool:
        return self.stop_path.exists()

    def may_restart(self, role: Role) -> bool:
        now = self.clock()
        role.restarts = [at for at in role.restarts if now - at < RESTART_WINDOW_S]
        if len(role.restarts) >= MAX_RESTARTS:
            return False
        role.restarts.append(now)
        return True

    # ------------------------------------------------------------------ cycle

    def start_all(self) -> None:
        core, ui = self.plan.roles[0], self.plan.roles[1]
        # Publié dès le début (`phase: starting`) : une seconde invocation sait qu'une instance démarre, et dans quel mode.
        self.write_state()
        self.start_role(core)
        self.take_assistant(self.wait_ready(core, self.plan.core_url + "/v1/health", headers=self.core_headers))
        # Slice 12 : l'UI et la Voix se lancent l'une à côté de l'autre dès que Core répond ; leurs imports
        # (5 s et 3 s) ne dépendent pas l'une de l'autre, et la Voix n'a besoin que de `/v1/health`. On n'attend
        # l'UI qu'une fois tout le monde lancé (avant : UI prête, PUIS Voix lancée).
        self.start_role(ui)
        for role in self.plan.roles[2:]:
            if role.name == "voice":
                self.sync_voice(role, force=True)
            else:
                self.start_role(role)
        self.wait_ready(ui, self.plan.ui_url + "api/status")
        self.phase = PHASE_RUNNING
        self.write_state()
        self.log.emit("running", "JARVIS démarré", phase=self.phase, assistant_mode=self.plan.assistant.mode.value)
        if self.plan.open_browser:
            self.open_url(self.plan.ui_url)
        else:
            self.log.emit("browser_not_opened", "page non ouverte (JARVIS_OPEN_BROWSER=0)", url=self.plan.ui_url)

    # ------------------------------------------------------------------ bloc `assistant` de Core (§ 8, § 9.4)

    def take_assistant(self, body: Any) -> bool:
        """Relayer le bloc `assistant` d'un corps de `/v1/health` (mode assistant seulement) ; vrai s'il a changé.

        Corps illisible ou bloc absent : le dernier bloc connu reste publié (jamais un état inventé)."""

        if not self.plan.assistant.is_symphonia:
            return False
        try:
            health = json.loads(body) if isinstance(body, (bytes, str)) else None
        except ValueError:
            health = None
        block, problem = assistant_block_from_health(health)
        if problem is not None:
            return False
        if block == self.assistant_block:
            return False
        before = (self.assistant_block or {}).get("connection")
        self.assistant_block = block
        self.log.emit("assistant_status", f"Symphonia : {block.get('connection')}", previous=before,
                      connection=block.get("connection"), reason=block.get("reason"))
        return True

    def refresh_assistant(self, *, force: bool = False) -> None:
        now = self.clock()
        if not self.plan.assistant.is_symphonia or (not force and now - self._assistant_checked_at < ASSISTANT_REFRESH_S):
            return
        self._assistant_checked_at = now
        ok, body = self.probe(self.plan.core_url + "/v1/health", headers=self.core_headers())
        if ok and self.take_assistant(body):
            self.write_state()

    def watch(self) -> int:
        while not self.stopping:
            if self.stop_requested():
                self.log.emit("stop_requested", "Arrêt demandé (Quitter JARVIS)")
                return 0
            self.refresh_assistant()
            for role in self.plan.roles:
                if role.name == "voice":
                    self.sync_voice(role)
                if role.abandoned or role.process is None:
                    continue
                code = role.process.poll()
                if code is None:
                    continue
                role.last_exit = code
                if role.name == "voice" and not self._voice_wanted(role):
                    # Sortie voulue (voix coupée : Voice s'arrête d'elle-même) ou clé retirée : pas de relance.
                    self._close_tree(role)
                    role.process = None
                    self.log.emit("voice_exited_held", f"voice arrêtée (code {code}), tenue : {role.held}",
                                  role=role.name, exit_code=code, code=role.held)
                    self.write_state()
                    continue
                if role.name == "voice" and code == 0:
                    # Voice s'est libérée d'elle-même (« voix coupée » vue par elle avant le lanceur, puis rallumée) :
                    # pas un plantage. Relance par `sync_voice`, selon la préférence COURANTE (reprise QA m2).
                    self._close_tree(role)
                    role.process = None
                    now = self.clock()
                    role.clean_exits = [at for at in role.clean_exits if now - at < RESTART_WINDOW_S] + [now]
                    if len(role.clean_exits) > VOICE_CLEAN_EXITS_MAX:
                        role.abandoned = True
                        self.log.emit("child_abandoned", f"voice abandonnée après {VOICE_CLEAN_EXITS_MAX} sorties propres",
                                      level="warning", role=role.name, clean_exits=len(role.clean_exits))
                    else:
                        self.log.emit("voice_exited_clean", "voice s'est arrêtée proprement : relance selon la préférence",
                                      role=role.name, exit_code=0)
                        self._voice_checked_at = float("-inf")
                    self.write_state()
                    continue
                self.log.emit("child_exited", f"{role.name} arrêté (code {code})", level="warning" if role.essential else "info",
                              role=role.name, exit_code=code, tail=tail(self._log_path(role), 6))
                self._close_tree(role)
                if not self.may_restart(role):
                    if role.essential:
                        raise LaunchError("child_crash_loop", f"Maestro s'est arrêté : {role.name} redémarrait sans cesse.",
                                          tail(self._log_path(role), 12))
                    role.abandoned = True
                    self.log.emit("child_abandoned", f"{role.name} abandonné après {MAX_RESTARTS} arrêts", level="warning",
                                  role=role.name)
                    self.write_state()
                    continue
                self.start_role(role)
                if role.name == "core":
                    self.wait_ready(role, self.plan.core_url + "/v1/health", headers=self.core_headers)
                self.write_state()
            self.sleep(POLL_S)
        return 0

    # ------------------------------------------------------------------ voix (préférence et clé)

    def _decide_voice(self, running: bool) -> Any:
        try:
            return self.voice_gate(running)
        except Exception as exc:  # noqa: BLE001 - capture: the voice is optional; start it and let it say its own error
            self.log.emit("voice_gate_failed", f"préférence de voix illisible : {type(exc).__name__}: {exc}"[:300],
                          level="warning", role="voice")
            from jarvis.runtime.voice_lifecycle import LaunchDecision

            return LaunchDecision(True, None)

    def _voice_wanted(self, role: Role) -> bool:
        decision = self._decide_voice(False)
        self._apply_hold(role, None if decision.start else decision.code)
        return decision.start

    def _apply_hold(self, role: Role, code: str | None) -> None:
        if code == role.held:
            return
        previous, role.held = role.held, code
        if code is None:
            self.log.emit("voice_released", f"voix autorisée (était tenue : {previous})", role=role.name,
                          previous=previous)
        else:
            self.log.emit("voice_held", f"voix tenue : {code}", level="info" if code == "voice_off" else "warning",
                          role=role.name, code=code)

    def sync_voice(self, role: Role, *, force: bool = False) -> None:
        """Accorde la Voix à la préférence et à la clé : la démarre, l'arrête, ou la tient avec son code."""

        now = self.clock()
        if not force and now - self._voice_checked_at < VOICE_GATE_EVERY_S:
            return
        self._voice_checked_at = now
        running = role.process is not None and role.process.poll() is None
        decision = self._decide_voice(running)
        held_before = role.held
        changed = False
        if decision.start:
            if role.held is not None:
                # rallumée : une Voix abandonnée a une nouvelle chance
                role.abandoned, role.restarts, role.clean_exits = False, [], []
            self._apply_hold(role, None)
            if role.process is None and not role.abandoned:
                self.start_role(role)
                changed = True
        else:
            self._apply_hold(role, decision.code)
            if running and decision.stop_running:
                self.log.emit("voice_stopping", "voix coupée par l'utilisateur : arrêt de Voice", role=role.name,
                              code=decision.code)
                self.stop_role(role)
                self._close_tree(role)
                role.process = None
                changed = True
                self.log.emit("child_stopped", f"{role.name} arrêté", role=role.name, reason=decision.code)
        # Une tenue qui change (clé absente -> voix coupée, etc.) est publiée aussi : `launcher.json` dit la vérité.
        if (changed or role.held != held_before) and not force:
            self.write_state()

    def _close_tree(self, role: Role) -> None:
        tree, role.tree = role.tree, None
        if tree is None:
            return
        try:
            tree.terminate()
        except OSError as exc:
            self.log.emit("job_terminate_failed", f"{role.name} : {exc}", level="warning", role=role.name)
        for _ in range(20):
            try:
                if tree.close_if_empty():
                    return
            except OSError as exc:
                self.log.emit("job_close_failed", f"{role.name} : {exc}", level="warning", role=role.name)
                return
            self.sleep(0.1)

    def role_stop_path(self, role: Role) -> Path:
        return self.plan.runtime_root / f"stop-{role.name}.request"

    def request_stop(self, role: Role) -> bool:
        """Demande d'arrêt propre (Core, Control Center) ; faux si le rôle ne la lit pas ou si l'écriture échoue."""

        if role.name not in GRACEFUL_ROLES:
            return False
        try:
            self.role_stop_path(role).write_text(utc_now() + "\n", encoding="utf-8")
            return True
        except OSError as exc:
            self.log.emit("child_stop_request_failed", f"{role.name} : demande d'arrêt non écrite ({exc})",
                          level="warning", role=role.name)
            return False

    def stop_role(self, role: Role) -> None:
        """Demande d'arrêt, attente bornée (`STOP_GRACE_S`), puis seulement `terminate` et `kill` (revue m6)."""

        process = role.process
        if process is None or process.poll() is not None:
            return
        if self.request_stop(role):
            deadline = self.clock() + STOP_GRACE_S
            while process.poll() is None and self.clock() < deadline:
                self.sleep(POLL_S)
            if process.poll() is not None:
                self.log.emit("child_stopped_cleanly", f"{role.name} arrêté proprement (code {process.poll()})",
                              role=role.name)
                return
            self.log.emit("child_stop_timeout", f"{role.name} ne s'est pas arrêté en {STOP_GRACE_S:.0f} s : arrêt forcé",
                          level="warning", role=role.name)
        try:
            process.terminate()
            process.wait(timeout=KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            process.kill()
        except OSError as exc:
            self.log.emit("child_stop_failed", f"{role.name} : {exc}", level="warning", role=role.name)

    def stop_all(self) -> None:
        self.stopping = True
        if self.phase != PHASE_STOPPING and self.state_path.exists():
            self.phase = PHASE_STOPPING
            try:
                self.write_state()
            except (OSError, LaunchError) as exc:
                self.log.emit("state_write_failed", f"phase « stopping » non publiée : {exc}", level="warning")
        order = [role for role in self.plan.roles if role.name != "core"] + [r for r in self.plan.roles if r.name == "core"]
        for role in order:
            self.stop_role(role)
            self._close_tree(role)
            if role.name in GRACEFUL_ROLES:
                try:
                    self.role_stop_path(role).unlink(missing_ok=True)
                except OSError as exc:  # the next launch deletes it before starting this role (start_role)
                    self.log.emit("state_cleanup_failed", f"demande d'arrêt de {role.name} non effacée : {exc}",
                                  level="warning", role=role.name)
            if role.log is not None:
                role.log.close()
                role.log = None
            self.log.emit("child_stopped", f"{role.name} arrêté", role=role.name)

    def run(self) -> int:
        try:
            self.stop_path.unlink(missing_ok=True)
            self.start_all()
            return self.watch()
        except LaunchError as exc:
            self.log.emit("failed", str(exc), level="error", code=exc.code, detail=exc.detail[:2000])
            self.notify(TITLE, f"{exc}\n\nDétails : {self.plan.runtime_root / LOG_DIR / 'launcher.log'}")
            return report_exit(EXIT_FAILED, exc.code, str(exc))
        except KeyboardInterrupt:
            self.log.emit("interrupted", "Arrêt par Ctrl+C")
            return report_exit(EXIT_INTERRUPTED, "interrupted", "Arrêt par Ctrl+C")
        finally:
            self.stop_all()
            self.clear_state()


def ensure_home(installation: Installation) -> list[str]:
    """Crée `data\\`, `runtime\\`, `config\\` sous la maison du produit (produit installé seulement)."""

    home = installation.home
    if home is None:
        return []
    created = []
    for name, path in (("data", home.data), ("runtime", home.runtime), ("config", home.config)):
        if not path.is_dir():
            path.mkdir(parents=True, exist_ok=True)
            created.append(name)
    return created


def reopen_running(runtime_root: Path, *, open_url: Callable[[str], Any]) -> bool:
    try:
        state = json.loads((runtime_root / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    url = state.get("ui_url") if isinstance(state, dict) else None
    if isinstance(url, str) and url.startswith("http://127.0.0.1:"):
        open_url(url)
        return True
    return False


# ---------------------------------------------------------------------- mode assistant Symphonia (contrat Desktop § 9)


def running_mode(runtime_root: Path) -> tuple[str, str | None] | None:
    """`(mode, origine)` de l'instance qui tient le verrou, lu dans son `launcher.json` ; `None` si illisible.

    v2 : `assistant_mode` (le mode configuré), sinon le bloc `assistant` publié ; v1 (lanceur d'avant la Slice 05) :
    le mode local, seul mode qui existait."""

    try:
        state = json.loads((runtime_root / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    for key in ("assistant_mode", "assistant"):
        block = state.get(key)
        if isinstance(block, dict) and block.get("mode") in (AssistantMode.LOCAL.value, AssistantMode.SYMPHONIA.value):
            origin = block.get("symphonia_origin")
            return block["mode"], origin if isinstance(origin, str) else None
    if state.get("schema_version") == 1:
        return AssistantMode.LOCAL.value, None
    return None


def same_mode(running: tuple[str, str | None], config: AssistantModeConfig) -> bool:
    return running[0] == config.mode.value and (not config.is_symphonia or running[1] == config.symphonia_origin)


def deposit_login_link(runtime_root: Path, environ: Mapping[str, str], log: LauncherLog) -> Path | None:
    """Déposer le lien de connexion dans la boîte de Core (`<runtime>/symphonia-login-link`, § 2 et § 9.2 point 3).

    Source : `JARVIS_SYMPHONIA_LOGIN_LINK`, sinon le fichier `JARVIS_SYMPHONIA_LOGIN_LINK_FILE` (effacé après le
    dépôt). Écriture atomique, droits du seul utilisateur. Jamais copié ailleurs, jamais journalisé ni dit (ni le lien,
    ni le chemin du fichier). Rien à déposer : `None`. Lien illisible ou mal formé : `LaunchError` (sortie 2).
    """

    inline = str(environ.get(LOGIN_LINK_ENV) or "").strip()
    source = str(environ.get(LOGIN_LINK_FILE_ENV) or "").strip()
    if not inline and not source:
        return None
    if inline:
        text, origin = inline, "env"
    else:
        try:
            text, origin = Path(source).read_text(encoding="utf-8").strip(), "file"
        except (OSError, UnicodeDecodeError) as exc:
            raise LaunchError("login_link_unreadable", f"Le fichier du lien de connexion ({LOGIN_LINK_FILE_ENV}) est "
                              "illisible.", type(exc).__name__) from exc
    try:
        login_link_token(text)
    except WireError as exc:
        raise LaunchError(exc.code, "Le lien de connexion Symphonia fourni n'est pas un lien de connexion valable.",
                          exc.code) from exc
    inbox = login_link_inbox(runtime_root)
    inbox.parent.mkdir(parents=True, exist_ok=True)
    temp = inbox.with_name(f"{inbox.name}.{os.getpid()}.tmp")
    try:
        temp.unlink(missing_ok=True)
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text + "\n")
        os.replace(temp, inbox)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise LaunchError("login_link_undeposited", "Le lien de connexion n'a pas pu être remis à Maestro.",
                          type(exc).__name__) from exc
    if origin == "file":
        try:
            Path(source).unlink()
        except OSError as exc:
            log.emit("login_link_source_kept", f"fichier source du lien non effacé ({type(exc).__name__})",
                     level="warning")
    log.emit("login_link_deposited", "Lien de connexion Symphonia remis à Core", source=origin)
    return inbox


def withdraw_login_link(inbox: Path | None, log: LauncherLog) -> None:
    """Retirer un lien déposé que personne ne consommera (autre mode, ports occupés) : aucun secret ne traîne."""

    if inbox is None:
        return
    try:
        inbox.unlink(missing_ok=True)
    except OSError as exc:
        log.emit("login_link_withdraw_failed", f"lien déposé non retiré ({type(exc).__name__})", level="warning")


def port_open(host: str, port: int, *, timeout_s: float = PORT_PROBE_TIMEOUT_S) -> bool:
    """Vrai si quelque chose accepte une connexion TCP sur `host:port` (boucle locale)."""

    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def busy_ports(plan: LaunchPlan, probe: Callable[[str, int], bool] = port_open) -> list[str]:
    """`["core 127.77.0.1:17653", …]` : les ports du plan déjà occupés (Jarvis lancé hors lanceur, autre application)."""

    from urllib.parse import urlsplit

    busy = []
    for name, url in (("core", plan.core_url), ("ui", plan.ui_url)):
        parts = urlsplit(url)
        if parts.hostname and parts.port and probe(parts.hostname, parts.port):
            busy.append(f"{name} {parts.hostname}:{parts.port}")
    return busy


def main(*, notify: Callable[[str, str], None] = default_notify, environ: Mapping[str, str] | None = None,
         cli_mode: str | None = None, cli_url: str | None = None, state_file: str | None = None,
         open_url: Callable[[str], Any] = webbrowser.open, port_probe: Callable[[str, int], bool] = port_open,
         launcher_factory: Callable[..., Any] | None = None) -> int:
    """Point d'entrée de `python -m jarvis launch`. Ne lève jamais : chaque refus est vu, écrit, et code la sortie.

    Sorties (§ 9.3) : 0 ouvert / déjà ouvert dans le même mode / arrêt propre ; 1 échec du lancement ; 2 configuration
    refusée (en mode local, un refus garde la sortie 1 d'avant) ; 3 `ports_in_use` ; 4 `already_running_other_mode` ;
    130 Ctrl+C.
    """

    env = os.environ if environ is None else environ
    try:
        assistant = resolve_assistant_mode(cli_mode=cli_mode, cli_url=cli_url, environ=env)
    except AssistantModeError as exc:
        where = fallback_log(exc)
        notify(TITLE, f"Maestro ne peut pas démarrer : {exc}\n\nDétails : {where}")
        return report_exit(EXIT_REFUSED, exc.code, str(exc))
    refused_exit = EXIT_REFUSED if assistant.is_symphonia else EXIT_FAILED
    try:
        installation = detect_installation(env)
        if installation.mode is not InstallMode.INSTALLED and not assistant.is_symphonia:
            # Revue m5 : sans marqueur, `launch` visait les ports et les données du JARVIS de développement (sur ce
            # poste, celui de l'utilisateur : Errno 10048 en boucle). Le développement garde ses propres commandes ;
            # le mode assistant Symphonia, lui, est admis depuis un checkout (Desktop en développement, § 9.1).
            raise LaunchError("not_installed_product",
                              "ce dossier n'est pas un Maestro installé (marqueur du produit absent). Ouvrez Maestro "
                              "depuis le menu Démarrer ; en développement, lancez « python -m jarvis core » et "
                              "« python -m jarvis control-center ».", str(installation.code_root))
        created = ensure_home(installation)
        plan = plan_from_environment(environ, assistant=assistant,
                                     state_file=Path(state_file).expanduser().resolve() if state_file else None)
    except Exception as exc:  # noqa: BLE001 - surfaced: visible notice + %TEMP% log, then a coded exit
        where = fallback_log(exc)
        notify(TITLE, f"Maestro ne peut pas démarrer : {exc}\n\nDétails : {where}")
        return report_exit(refused_exit, getattr(exc, "code", None) or "launch_refused", str(exc))
    from jarvis.runtime.journal import RuntimeJournal

    plan.runtime_root.mkdir(parents=True, exist_ok=True)
    log = LauncherLog(plan.runtime_root / LOG_DIR / "launcher.log", RuntimeJournal(plan.runtime_root))
    log.emit("start", "Lanceur démarré", mode=installation.mode.value, created=created, pid=os.getpid(),
             assistant_mode=assistant.mode.value, symphonia_origin=assistant.symphonia_origin,
             mode_source=assistant.source, state_file=plan.state_file is not None,
             launch_id=plan.env[LAUNCH_ID_ENV])
    deposited: Path | None = None
    if assistant.is_symphonia:
        try:
            deposited = deposit_login_link(plan.runtime_root, env, log)
        except LaunchError as exc:
            log.emit("refused", str(exc), level="error", code=exc.code, detail=exc.detail[:200])
            notify(TITLE, f"Maestro ne peut pas démarrer : {exc}")
            return report_exit(EXIT_REFUSED, exc.code, str(exc))
    lock = InstanceLock(plan.runtime_root / LOCK_FILE)
    if not lock.acquire():
        running = running_mode(plan.runtime_root)
        if assistant.is_symphonia and running is not None and not same_mode(running, assistant):
            withdraw_login_link(deposited, log)
            message = (f"Maestro est déjà ouvert dans un autre mode ({running[0]}"
                       f"{' · ' + running[1] if running[1] else ''}) : fermez-le (Quitter Maestro) puis relancez.")
            log.emit("already_running_other_mode", message, level="warning", running_mode=running[0],
                     running_origin=running[1])
            notify(TITLE, message)
            return report_exit(EXIT_OTHER_MODE, "already_running_other_mode", message)
        reopened = reopen_running(plan.runtime_root, open_url=open_url if plan.open_browser else (lambda _url: None))
        opened = reopened and plan.open_browser
        # Même mode (ou instance encore en démarrage, `launcher.json` illisible) : la page est rouverte, le lien déposé
        # renouvelle la session de l'instance en cours (son Core consomme la boîte), sortie 0.
        log.emit("already_running", "JARVIS est déjà ouvert : page rouverte" if opened else
                 "JARVIS est déjà ouvert (page non rouverte : JARVIS_OPEN_BROWSER=0)" if reopened else "JARVIS démarre déjà",
                 reopened=opened, login_link_renewed=deposited is not None)
        return EXIT_OK
    try:
        if assistant.is_symphonia:
            busy = busy_ports(plan, port_probe)
            if busy:
                withdraw_login_link(deposited, log)
                message = (f"Un Maestro lancé hors de ce lanceur, ou une autre application, occupe déjà ses ports "
                           f"({', '.join(busy)}) : fermez-le puis relancez.")
                log.emit("ports_in_use", message, level="error", ports=busy)
                notify(TITLE, message)
                return report_exit(EXIT_PORTS_IN_USE, "ports_in_use", message)
        factory = launcher_factory or Launcher
        return factory(plan, log=log, notify=notify, open_url=open_url).run()
    finally:
        lock.release()
        log.emit("exit", "Lanceur arrêté")
