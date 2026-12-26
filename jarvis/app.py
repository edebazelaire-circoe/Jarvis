from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
import sqlite3
from pathlib import Path
import sys
import threading
import time
import webbrowser

from jarvis.adapters.barehands_board import BarehandsBoardClient
from jarvis.adapters.file_change_notifier import FileChangeNotifier
from jarvis.adapters.process_tree import ref_alive
from jarvis.audio.capture import SoundDeviceRecorder
from jarvis.audio.ptt import PTTKeyListener
from jarvis.config import AppConfig
from jarvis.domain.agenda_reminders import load_settings as load_agenda_settings
from jarvis.domain.errors import JarvisError
from jarvis.environment import load_project_environment
from jarvis.runtime.crash_guard import install_asyncio_crash_guard, install_crash_guard, report_fatal
from jarvis.runtime.factory import create_runtime
from jarvis.runtime.health import run_health_checks
from jarvis.runtime.settings_pages import settings_destination
from jarvis.runtime.voice import VoiceRuntime
from jarvis.security.session_token import generate_session_token


ROOT = Path(__file__).resolve().parents[1]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="Maestro local assistant")
    parser.add_argument("--config", help="Path to legacy jarvis.toml")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="Run legacy push-to-talk fallback")
    run.add_argument("--no-preflight", action="store_true")
    text = sub.add_parser("text", help="Run one legacy text turn")
    text.add_argument("message")
    health = sub.add_parser("health", help="Print legacy component health")
    health.add_argument("--skip-audio", action="store_true")
    sub.add_parser("reindex", help="Rebuild the disposable Markdown search index")
    for name, help_text in (("core", "Run persistent v0.2 Core daemon"),
                            ("voice", "Run v0.2 wake-word + Realtime Voice client"),
                            ("control-center", "Run Maestro visualizer + Control Center + local Claude agent")):
        _add_mode_arguments(sub.add_parser(name, help=help_text))
    launch = sub.add_parser("launch", help="Start Maestro (Core, Control Center, Voice) once and open its page; "
                                           "installed product, or a development checkout in Symphonia assistant mode")
    _add_mode_arguments(launch)
    launch.add_argument("--state-file", help="Also publish launcher.json at this path (Symphonia Desktop)")
    # Installer / lire les modèles openWakeWord (jarvis-wake-word, Issue 002) :
    # action explicite de l'utilisateur, jamais lancée par Voice.
    wake_word = sub.add_parser("wake-word", help="Install or check the openWakeWord models (explicit, with network)")
    wake_word_actions = wake_word.add_subparsers(dest="wake_action", required=True)
    wake_word_install = wake_word_actions.add_parser("install", help="Download and verify the three models (asks first)")
    wake_word_install.add_argument("--yes", "-y", action="store_true", help="Accept the download without asking")
    wake_word_status = wake_word_actions.add_parser("status", help="Show which models are installed and verified (no network)")
    wake_word_status.add_argument("--json", action="store_true")
    sub.add_parser("drive-auth", help="Authorize Google Drive access once and store the token")
    sub.add_parser("drive-mcp", help="Serve the Google Drive MCP tools over stdio")
    # Support (Slice 05 presentation-edition) : rend le contenu d'origine d'une sauvegarde scellée de secrets locaux.
    restore = sub.add_parser("secrets-restore", help="Write the original content of a sealed secrets backup (support)")
    restore.add_argument("backup", help="<file>.plain-backup[.N].dpapi")
    restore.add_argument("out", help="Output file (must not exist); it holds plaintext keys: delete it after use")
    # Support (Slice 10 presentation-edition, docs/release.md) : zip borné et masqué, sans contenu de l'utilisateur.
    support = sub.add_parser("support-bundle", help="Write a bounded, redacted support bundle (no conversations, no keys)")
    support.add_argument("--out", help="Folder for the zip (default: <runtime>/support)")
    support.add_argument("--full", action="store_true",
                         help="Problem report: also the masked state databases, active Board memory and settings")
    support.add_argument("--description", help="What went wrong, in your words (masked, --full only)")
    # Lancée par le CLI du cerveau via `--mcp-config` (scene.enabled), pas par
    # un humain : stdout est le protocole MCP.
    sub.add_parser("display-mcp", help="Serve the brain scene display MCP tools over stdio")
    # Même chose pour Bare Hands (Slice 12), lancée quand l'interrupteur
    # `barehands_test_mode.enabled` est vrai : elle joint le Control Center.
    sub.add_parser("barehands-mcp", help="Serve the brain Bare Hands MCP tools over stdio")
    # Les réglages du Control Center, ouverts au cerveau (20/09/2026, règle de
    # l'utilisateur : ce qu'il fait dans l'interface, JARVIS doit le faire
    # aussi). Contrairement aux deux précédentes, celle-ci est déclarée
    # **sans condition** : c'est elle qui porte les interrupteurs maîtres, donc
    # la retirer avec l'un d'eux enfermerait le cerveau dans l'état éteint.
    sub.add_parser("console-mcp", help="Serve the Control Center settings MCP tools over stdio")
    # La passerelle de découverte (plugins MCP, Slice 04) : `list_tools(intent)`
    # et `call_tool`, lancée par le CLI du cerveau (Slice 05) ; elle joint Core.
    sub.add_parser("tools-mcp", help="Serve the intent-aware tool discovery gateway (jarvis-tools) over stdio")
    # Contexts, enregistrements et preuves (session-context-recording, Slice 09) :
    # façade du cerveau sur les routes `/api/contexts*`, `/api/captures*`,
    # `/api/artifacts*` du Control Center, sans interrupteur ; Core possède tout.
    sub.add_parser("capture-mcp", help="Serve the brain capture, context and evidence MCP tools over stdio")
    # Boards, Sessions, mémoire et liens des Boards (board-memory-workspace-inspector, Slice 06) :
    # façade du cerveau sur `/api/boards*`, `/api/sessions*`, `/api/workspace/*`, sans interrupteur.
    sub.add_parser("presentation-mcp", help="Serve the brain Presentation Studio MCP tools over stdio")
    sub.add_parser("remotion-mcp", help="Serve the brain Remotion capability MCP tools over stdio")
    sub.add_parser("memory-mcp", help="Serve the brain long-term memory and knowledge MCP tools over stdio")
    sub.add_parser("workspace-mcp", help="Serve the brain Board, Session and Board memory MCP tools over stdio")
    # Le banc d'essai Bare Hands (Slice 10) : rejouer une trace enregistrée sous
    # plusieurs configurations et comparer des mesures, au lieu de changer un
    # seuil à l'estime et de refaire le geste. Appelée par un développeur.
    replay = sub.add_parser(
        "barehands-replay",
        help="Replay a recorded Bare Hands trace under several configurations and compare metrics")
    replay.add_argument("trace", help="Path to a trace under runtime/barehands-traces/, or the golden trace")
    replay.add_argument(
        "--config", action="append", default=[],
        metavar="NAME=JSON",
        help=("A configuration to replay, e.g. "
              "souple='{\"filter\":{\"minCutoffHz\":0.3}}'. Repeat it: comparing one "
              "configuration to itself says nothing, so at least two are required."))
    replay.add_argument("--json", action="store_true", help="Print the raw comparison as JSON")
    # Appelée par le CLI d'agent lui-même, pas par un humain : elle lit
    # l'appel d'outil sur stdin et rend la décision d'aiguillage sur stdout.
    routing_hook = sub.add_parser("routing-hook", help="Apply the sub-agent routing policy to one agent CLI tool call")
    routing_hook.add_argument("--runtime-root", default="")
    # Slice 05 (organic-agent-orchestration) : le CLI qui lance ce hook déclare le type d'agent restreint.
    routing_hook.add_argument("--spawn-guard", action="store_true")
    from jarvis.runtime.owner_voice import add_parser as add_owner_voice_parser

    add_owner_voice_parser(sub)
    return parser


def _add_mode_arguments(parser: argparse.ArgumentParser) -> None:
    """`--mode` / `--symphonia-url` (`docs/symphonia-assistant-mode.md` § 1) : lus par le résolveur unique.

    Jamais d'identifiant ici : le lien de connexion arrive par l'environnement ou un fichier (§ 2)."""

    from jarvis.domain.symphonia_assistant import CLI_MODE_LOCAL, CLI_MODE_SYMPHONIA

    parser.add_argument("--mode", choices=(CLI_MODE_LOCAL, CLI_MODE_SYMPHONIA), default=None,
                        help="local (default: Maestro's own brain) or symphonia-assistant (the Symphonia Personal "
                             "Assistant is the main brain)")
    parser.add_argument("--symphonia-url", dest="symphonia_url", default=None,
                        help="Symphonia origin, http(s)://host[:port] (http only to this machine)")


def _apply_cli_assistant_mode(args) -> None:
    """Porter `--mode` / `--symphonia-url` dans l'environnement du processus, avant toute composition.

    Chaque lecteur (composition du cerveau de Core, Voix, Control Center) relit le mode par le même résolveur
    (`resolve_assistant_mode`) dans `os.environ` ; ses enfants (MCP, CLI) héritent du même fait. Sans option, rien
    n'est touché : l'environnement (ou le défaut local) décide. Un refus lève `AssistantModeError` → `main` écrit
    `Jarvis: …` et sort en 2.
    """

    cli_mode, cli_url = getattr(args, "mode", None), getattr(args, "symphonia_url", None)
    if cli_mode is None and cli_url is None:
        return
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode

    os.environ.update(resolve_assistant_mode(cli_mode=cli_mode, cli_url=cli_url, environ=os.environ).to_environment())


def _barehands_replay(args) -> int:
    """Rejouer une trace sous plusieurs configurations, et dire ce qui change.

    RÈGLE ZÉRO, version terminal : la sortie nomme ce qui a **bougé** d'une
    configuration à l'autre. Une table de nombres identiques et un axe sans
    effet se lisent autrement pareil, et on conclurait « ce réglage ne change
    rien » d'un réglage qui n'a pas été appliqué. Un refus dit sa cause au lieu
    de rendre un tableau vide.
    """

    import json as _json

    from jarvis.runtime import barehands_replay

    configs = []
    for raw in args.config or []:
        name, _, body = raw.partition("=")
        if not _:
            print(f"--config attend NOM=JSON ; reçu « {raw} »", file=sys.stderr)
            return 2
        try:
            configs.append({"name": name, "config": _json.loads(body or "{}")})
        except ValueError as exc:
            print(f"--config {name} : JSON illisible ({exc})", file=sys.stderr)
            return 2
    if not configs:
        # Le défaut utile : l'usine contre elle-même ne dirait rien, donc on
        # propose l'usine contre un filtre plus doux, qui est la comparaison
        # que neuf développeurs sur dix veulent faire en premier.
        configs = [{"name": "usine", "config": {}},
                   {"name": "filtre-doux", "config": {"filter": {"minCutoffHz": 0.3}}}]
    try:
        report = barehands_replay.compare(Path(args.trace), configs)
    except barehands_replay.ReplayUnavailable as exc:
        print(f"Rejeu impossible : {exc}", file=sys.stderr)
        return 3
    except (barehands_replay.ReplayFailed, ValueError) as exc:
        print(f"Rejeu refusé : {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(_json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    names = [row["name"] for row in report["rows"]]
    width = max(len(key) for key in barehands_replay.METRIC_KEYS) + 2
    print(f"{'mesure':<{width}}" + "".join(f"{name:>22}" for name in names))
    for key in barehands_replay.METRIC_KEYS:
        cells = []
        for row in report["rows"]:
            value = row["metrics"][key]
            # `null` est une **absence**, et il s'écrit comme telle : « 0 » se
            # lirait « mesuré, et parfait ».
            cells.append("non mesuré" if value is None
                         else f"{value:.6g}" if isinstance(value, float) else str(value))
        moved = " *" if key in report["changed"] else "  "
        print(f"{key:<{width}}" + "".join(f"{cell:>22}" for cell in cells) + moved)
    if report["identical"]:
        print("\nAucune mesure n'a bougé : soit les configurations sont équivalentes, "
              "soit cette trace ne contient rien qui les distingue.")
    else:
        print(f"\n* a bougé : {', '.join(report['changed'])}")
    return 0


async def _drive_auth() -> int:
    from jarvis.adapters.google_drive import GoogleDriveBackend
    from jarvis.domain.drive import DriveQuery
    from jarvis.runtime.drive_mcp import credential_paths

    secret, token = credential_paths()
    print(f"Autorisation Google Drive : un navigateur va s'ouvrir.\nSecret client : {secret}\nJeton : {token}")
    # `run_local_server` bloque jusqu'au consentement : hors du fil principal,
    # la boucle asyncio reste libre d'être interrompue au clavier.
    from jarvis.runtime.local_secrets import google_token_options

    # Commande explicite de l'utilisateur : la seule qui ouvre le navigateur de consentement.
    backend = await asyncio.to_thread(lambda: GoogleDriveBackend.from_oauth_files(
        secret, token, **{**google_token_options(), "interactive": True}))
    files = await backend.list_files(DriveQuery(limit=1))
    print(f"Drive autorisé. Jeton écrit dans {token}.")
    print(f"Vérification : {len(files)} fichier(s) visible(s) dans le Drive.")
    return 0


async def _drive_mcp() -> int:
    from jarvis.runtime.drive_mcp import build_server, read_only_from_env

    # `run_stdio_async` plutôt que `run` : ce dernier ouvre sa propre boucle,
    # que la boucle du CLI rendrait invalide.
    await build_server(read_only=read_only_from_env()).run_stdio_async()
    return 0


async def _display_mcp() -> int:
    from jarvis.runtime.display_mcp import serve_stdio

    return await serve_stdio()


async def _barehands_mcp() -> int:
    from jarvis.runtime.barehands_mcp import serve_stdio

    return await serve_stdio()


async def _console_mcp() -> int:
    from jarvis.runtime.settings_mcp import serve_stdio

    return await serve_stdio()


async def _memory_mcp() -> int:
    from jarvis.runtime.memory_mcp import serve_stdio

    return await serve_stdio()


async def _workspace_mcp() -> int:
    from jarvis.runtime.workspace_mcp import serve_stdio

    return await serve_stdio()


async def _remotion_mcp() -> int:
    from jarvis.runtime.remotion_mcp import serve_stdio

    return await serve_stdio()


async def _presentation_mcp() -> int:
    from jarvis.runtime.presentation_studio_mcp import serve_stdio

    return await serve_stdio()


async def _capture_mcp() -> int:
    from jarvis.runtime.capture_mcp import serve_stdio

    return await serve_stdio()


async def _tools_mcp() -> int:
    from jarvis.runtime.tools_gateway_mcp import serve_stdio

    return await serve_stdio()


async def _run_voice(config: AppConfig, *, no_preflight: bool) -> int:
    runtime = create_runtime(config, speech_enabled=True)
    if not no_preflight:
        runtime.recorder.preflight()
    await runtime.state.initialize()
    voice = VoiceRuntime(recorder=runtime.recorder, transcriber=runtime.transcriber, orchestrator=runtime.orchestrator, logger=runtime.logger)
    ptt = PTTKeyListener(config.runtime.ptt_key, on_press=voice.press, on_release=voice.release)
    print(f"Maestro PTT fallback prêt. Maintenez {config.runtime.ptt_key.upper()} pour parler.")
    try:
        await ptt.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        ptt.stop(); runtime.recorder.abort(); await runtime.state.cleanup()
    return 0


async def _run_text(config: AppConfig, message: str) -> int:
    runtime = create_runtime(config, speech_enabled=False)
    await runtime.state.initialize()
    try:
        result = await runtime.orchestrator.handle_text(message)
        print(result.text)
        if result.awaiting_confirmation:
            print(f"[confirmation:{result.action_id}]", file=sys.stderr)
        return 0
    finally:
        await runtime.state.cleanup()


async def _health(config: AppConfig, *, skip_audio: bool) -> int:
    token = generate_session_token()
    board = BarehandsBoardClient(config.board.url, token) if config.board.enabled else None
    recorder = SoundDeviceRecorder(sample_rate=config.audio.sample_rate, channels=config.audio.channels, input_device=config.audio.input_device)
    report = await run_health_checks(config, board=board, check_audio=not skip_audio, recorder=recorder)
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 1 if report.status == "fail" else 0


async def _reindex(config: AppConfig) -> int:
    from jarvis.adapters.markdown_memory import MarkdownMemoryBackend
    memory = MarkdownMemoryBackend(config.runtime.memory_dir)
    count = await memory.rebuild_index()
    print(f"Index reconstruit depuis Markdown: {count} document(s).")
    return 0


def _write_session_token(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(token, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    # Sous Windows, un client qui relit le jeton au même instant (Control
    # Center, MCP) bloque le remplacement : le verrou ne dure qu'une lecture.
    for attempt in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def _process_edition_value() -> str:
    from jarvis.runtime.product_edition_env import process_edition

    return process_edition().edition.value


def _calendar_backend_from_env():
    provider = os.getenv("JARVIS_CALENDAR_PROVIDER", "fake").strip().lower()
    if provider in {"", "fake", "none"}:
        return None
    from jarvis.domain.product_connectors import connector_policy
    from jarvis.runtime.product_edition_env import process_edition

    if provider == "google" and not connector_policy(process_edition()).offers_native_calendar:
        # Édition `presentation` : l'adaptateur natif Google Agenda n'est pas un connecteur du produit (D09) ;
        # l'agenda CIRCOE passe par Circuit Toolbox. Réglage ignoré, et dit (`core.calendar.native_excluded`).
        _NATIVE_CALENDAR_EXCLUDED.append(provider)
        return None
    if provider != "google":
        raise RuntimeError(f"Unsupported calendar provider: {provider}")
    from jarvis.adapters.google_calendar import GoogleCalendarBackend
    secret = os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET")
    token = os.getenv("GOOGLE_CALENDAR_TOKEN")
    if not secret or not token:
        raise RuntimeError("Google Calendar requires GOOGLE_CALENDAR_CLIENT_SECRET and GOOGLE_CALENDAR_TOKEN paths")
    from jarvis.runtime.local_secrets import google_token_options

    # Édition produit / produit installé : portées minimales et jeton scellé (`docs/product-connectors.md`).
    return _google_backend("google_calendar", lambda: GoogleCalendarBackend.from_oauth_files(
        Path(secret), Path(token), calendar_id=os.getenv("GOOGLE_CALENDAR_ID", "primary"), **google_token_options()))


def _drive_backend_from_env():
    provider = os.getenv("JARVIS_DRIVE_PROVIDER", "none").strip().lower()
    if provider in {"", "none", "fake"}:
        return None
    if provider != "google":
        raise RuntimeError(f"Unsupported drive provider: {provider}")
    from jarvis.adapters.google_drive import GoogleDriveBackend
    # Le même client OAuth sert l'agenda et Drive; seuls les jetons diffèrent,
    # parce qu'un jeton porte les portées accordées.
    secret = os.getenv("GOOGLE_DRIVE_CLIENT_SECRET") or os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET")
    token = os.getenv("GOOGLE_DRIVE_TOKEN")
    if not secret or not token:
        raise RuntimeError("Google Drive requires GOOGLE_DRIVE_CLIENT_SECRET and GOOGLE_DRIVE_TOKEN paths")
    from jarvis.runtime.local_secrets import google_token_options

    return _google_backend("google_drive", lambda: GoogleDriveBackend.from_oauth_files(
        Path(secret), Path(token), **google_token_options()))


#: `JARVIS_CALENDAR_PROVIDER=google` ignoré par l'édition (journalisé par `_announce_calendar_backend`).
_NATIVE_CALENDAR_EXCLUDED: list[str] = []


#: Connecteurs Google dont le consentement manque à ce démarrage de Core (produit : jamais de navigateur
#: ouvert par Core). Lus par `JarvisCoreApplication(connectors_needing_authorization=…)` : état
#: `needs_authorization` de `GET /v1/edition/connectors`, le flux relève de l'onboarding (Slice 07).
_GOOGLE_AUTHORIZATION_REQUIRED: set[str] = set()


def _google_backend(connector_id: str, build):
    from jarvis.adapters.google_oauth import GoogleAuthorizationRequired

    try:
        return build()
    except GoogleAuthorizationRequired:
        # Argued: Core still starts; the connector reads `needs_authorization`, journaled by Core at start.
        _GOOGLE_AUTHORIZATION_REQUIRED.add(connector_id)
        return None


def _mcp_allow_loopback_http() -> bool:
    """`JARVIS_MCP_ALLOW_LOOPBACK_HTTP=1` : plugins MCP en http vers le bouclage (développement seulement).

    Journalisé au démarrage de Core par `mcp.plugins.started` (`docs/mcp/plugins.md` §4.1).
    """
    return os.getenv("JARVIS_MCP_ALLOW_LOOPBACK_HTTP", "0").strip() == "1"


def _open_browser_enabled() -> bool:
    """`JARVIS_OPEN_BROWSER=0` : le Control Center n'ouvre aucun onglet à son démarrage.

    Défaut inchangé (un onglet du navigateur par défaut). Pour les bacs à sable et les tests : un onglet
    resté ouvert sur un port de bac à sable prendrait les ordres de Jarvis (`docs/OPERATIONS.md`).
    """
    return os.getenv("JARVIS_OPEN_BROWSER", "1").strip().lower() not in {"0", "false", "no", "off"}


#: Chemin du retour OAuth servi par le Control Center (`docs/mcp/plugins.md` §3.3, ARCH §14 C6).
MCP_OAUTH_CALLBACK_PATH = "/api/mcp/oauth/callback"
DEFAULT_UI_PORT = 17654


def _mcp_oauth_redirect_uri() -> str:
    """`http://127.0.0.1:<ui_port>/api/mcp/oauth/callback` (RFC 8252, bouclage).

    `ui_port` vient de `JARVIS_UI_PORT`, la **même** source que le Control
    Center (`_run_control_center`) : les deux processus sont lancés depuis le
    même environnement. Valeur illisible ⇒ port par défaut ; l'URI retenue est
    journalisée par `_mcp_connector`. Un changement de port fait réenregistrer
    le client OAuth (`VaultTokenStorage`).
    """

    raw = os.getenv("JARVIS_UI_PORT", str(DEFAULT_UI_PORT)).strip()
    port = int(raw) if raw.isdigit() and 0 < int(raw) < 65536 else DEFAULT_UI_PORT
    return f"http://127.0.0.1:{port}{MCP_OAUTH_CALLBACK_PATH}"


def _mcp_connector(allow_loopback_http: bool, journal):
    """Connecteur MCP distant, ou `None` si l'extra `mcp` manque (Core répond alors `mcp_connector_unavailable`)."""

    try:
        from jarvis.adapters.remote_mcp import SdkRemoteMcpConnector
    except ImportError as exc:
        journal.emit("mcp.plugins.connector_unavailable",
                     "SDK mcp absent (extra « mcp ») : plugins MCP listables mais non connectables",
                     level="warning", data={"exception_type": type(exc).__name__, "module": getattr(exc, "name", None)})
        return None
    redirect_uri = _mcp_oauth_redirect_uri()
    journal.emit("mcp.plugins.connector_ready", "connecteur MCP distant prêt",
                 data={"redirect_uri": redirect_uri, "allow_loopback_http": allow_loopback_http})
    return SdkRemoteMcpConnector(redirect_uri=redirect_uri, allow_loopback_http=allow_loopback_http)


def _control_center_url() -> str:
    """Boucle locale du Control Center, hôte de l'agent et de son endpoint."""
    return f"http://127.0.0.1:{int(os.getenv('JARVIS_UI_PORT', '17654'))}"


def _brain_backend_from_env():
    """Construire le `BrainBackend` injecté dans Core (Décisions 23 et 28).

    L'adaptateur vit dans `jarvis/adapters` et n'est jamais importé par
    `jarvis/core` : c'est ici, au composition root, qu'il est assemblé puis
    passé en paramètre, exactement comme l'agenda et Drive.

    Le mode est lu par le résolveur unique (`resolve_assistant_mode`,
    `docs/symphonia-assistant-mode.md` § 1) ; l'option `--mode` du lanceur pose
    les mêmes variables. Rien de posé = mode local : le backend vise la route
    agent-agnostique `POST /api/agent/ask`, le choix Claude/Codex reste une
    affaire du Control Center, et un Control Center absent donne un échec
    prononçable plutôt qu'une exception.

    Mode assistant Symphonia : le PA de la personne occupe l'emplacement
    (`SymphoniaPersonalAssistantBrainBackend`). Une configuration refusée lève
    `AssistantModeError` (Core ne démarre pas, sortie 2) : jamais de retour
    silencieux au cerveau local.
    """
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode

    timeout = os.getenv("JARVIS_BRAIN_TIMEOUT_S") or os.getenv("JARVIS_CLAUDE_TIMEOUT_S") or "600"
    mode = resolve_assistant_mode(environ=os.environ)
    if mode.is_symphonia:
        from jarvis.adapters.symphonia_brain import SymphoniaPersonalAssistantBrainBackend
        from jarvis.data_root import resolve_runtime_root

        from jarvis.adapters.barehands_capability import ControlCenterBarehands
        from jarvis.runtime import barehands_test_mode

        # Boîte de dépôt du lien (`<racine runtime>/symphonia-login-link`) : même racine que `V2Settings.load()`.
        # La capacité locale `barehands` (contrat C3, § 10) : Core → Control Center de cet ordinateur en boucle locale ;
        # annoncée seulement quand les modèles MediaPipe sont installés (même dossier que le Control Center).
        return SymphoniaPersonalAssistantBrainBackend(
            config=mode, runtime_root=resolve_runtime_root(), environ=os.environ, timeout_s=float(timeout),
            barehands=ControlCenterBarehands(base_url=_control_center_url(),
                                             vendor_root=barehands_test_mode.vendor_root(ROOT)))
    from jarvis.adapters.control_center_brain import ControlCenterBrainBackend

    return ControlCenterBrainBackend(base_url=_control_center_url(), timeout_s=float(timeout))


def _audio_recording_from_env(runtime_root: Path) -> dict[str, object]:
    """Enregistrement audio explicite dans Core (handoff session-context-recording, Slice 06).

    - source micro (`AudioRecordingSources`) : flux `sounddevice` propre à Core,
      même réglage d'appareil que Voice (`audio_input_device` des réglages du
      Control Center, sinon `JARVIS_AUDIO_INPUT_DEVICE`), relu à chaque
      démarrage d'enregistrement. `JARVIS_AUDIO_RECORDING=0` la retire
      (refus `unsupported_source`, comme avant la Slice 06) ;
    - réparation WAV après une mort de Core, toujours installée (des
      enregistrements d'une vie précédente peuvent attendre) ;
    - transcription : fournisseur OpenAI relu à chaque essai (clé ajoutée sans
      redémarrer Core -> `retry`), modèle `JARVIS_RECORDING_TRANSCRIPTION_MODEL`
      ou celui de la voie ambiante. Sans clé : `None`, la transcription est
      `unavailable`, l'enregistrement n'en dépend pas ;
    - écran (Slice 07, `ScreenCaptureSources`) : capture d'écran GDI sans
      dépendance, enregistrement par ffmpeg (extra `capture`, refusé
      `source_unavailable` s'il manque) ; `JARVIS_SCREEN_CAPTURE=0` retire le
      canal `screen`. La réparation MP4 fragmenté est toujours installée ;
    - enrichissement du Context actif (Slice 08) : fournisseur du modèle sans
      outil (`jarvis/runtime/context_enrichment_model.py`).
    """
    from jarvis.adapters.screen_capture import FragmentedMp4Repair, ScreenCaptureSources
    from jarvis.adapters.sounddevice_recording import AudioRecordingSources, WavCaptureRepair
    from jarvis.domain.capture import CaptureChannel
    from jarvis.runtime import credentials as creds
    from jarvis.runtime.audio_devices import SoundDeviceAudioDiagnostics, normalize_device_id

    def configured_device():
        overrides = _control_settings(runtime_root)
        raw = (overrides.get("audio_input_device") if "audio_input_device" in overrides
               else os.getenv("JARVIS_AUDIO_INPUT_DEVICE", ""))
        return normalize_device_id(raw)

    cache: dict[str, object] = {}

    def transcription():
        key = creds.secret_for(_control_settings(runtime_root), "openai")
        if not key:
            return None
        model = os.getenv("JARVIS_RECORDING_TRANSCRIPTION_MODEL", "").strip() or DEFAULT_AMBIENT_TRANSCRIPTION_MODEL
        if cache.get("key") != (key, model):
            from jarvis.adapters.openai_transcription import OpenAITranscriptionBackend

            cache["key"], cache["backend"] = (key, model), OpenAITranscriptionBackend(api_key=key, model=model)
        return cache["backend"]

    def flag(name: str) -> bool:
        return os.getenv(name, "1").strip().lower() not in {"0", "false", "no", "off"}

    screen = ScreenCaptureSources() if flag("JARVIS_SCREEN_CAPTURE") else None
    # Cibles audio (orbital-ui S04) : la même énumération que les réglages de Voice.
    sources = (AudioRecordingSources(configured_device=configured_device, others=screen,
                                     list_inputs=SoundDeviceAudioDiagnostics().list_devices)
               if flag("JARVIS_AUDIO_RECORDING") else screen)
    # Worker d'enrichissement du Context actif (Slice 08) : CLI Claude natif en
    # profil restreint sans outil, relu à chaque tour ; sinon `None` (worker
    # `unavailable`). `JARVIS_CONTEXT_ENRICHMENT=0` le coupe : état `disabled`, aucun sondage.
    from jarvis.runtime.context_enrichment_model import enrichment_model_provider
    enrichment = (enrichment_model_provider(lambda: _control_settings(runtime_root), cwd=ROOT,
                                            runtime_root=runtime_root)
                  if flag("JARVIS_CONTEXT_ENRICHMENT") else None)
    return {
        "capture_sources": sources,
        "capture_repairs": {CaptureChannel.AUDIO: WavCaptureRepair(), CaptureChannel.SCREEN: FragmentedMp4Repair()},
        "recording_transcription": transcription,
        "context_enrichment": enrichment,
        "context_enrichment_enabled": flag("JARVIS_CONTEXT_ENRICHMENT"),
    }


def _brain_availability_from_env() -> dict[str, object]:
    """Réglages de disponibilité du cerveau pour Core, actifs par défaut.

    - `JARVIS_SUPERSEDE_STALE_REPLIES` (défaut 0 depuis le 19/09/2026) : une
      nouvelle intention périmait la parole des tours précédents encore en file
      (retour n° 8). L'utilisateur a écarté cette règle mécanique d'ancienneté :
      une réponse encore cohérente doit être dite, et seul le cerveau en juge.
      Depuis le 28/09/2026 (Décision 48) la formulation d'une intention passée
      est retenue et remise au cerveau, qui la redit ou non. Poser `1` rétablit
      l'ancien comportement (dépendance invalidée en bloc) ; non réactivé.
    - `JARVIS_BRAIN_TURN_BUDGET_S` (défaut 8) : au-delà, le tour est signalé
      dans la trace (`core.brain.turn_slow`, `core.brain.turn_over_budget`).
    - `JARVIS_WORK_WAKE_INTERVAL_S` (défaut 10) : écart minimal entre deux
      réveils du cerveau par un changement de travail de fond. `0` réveille
      aussi vite que les changements arrivent ; une valeur négative est
      ignorée. Le réveil ne se déclenche jamais pendant un tour en vol.
    """
    from jarvis.core.brain_context import DEFAULT_WAKE_INTERVAL_S
    from jarvis.core.brain_service import DEFAULT_TURN_BUDGET_S

    supersede = os.getenv("JARVIS_SUPERSEDE_STALE_REPLIES", "0").strip().lower() in {"1", "true", "yes", "on"}
    try:
        budget = float(os.getenv("JARVIS_BRAIN_TURN_BUDGET_S") or DEFAULT_TURN_BUDGET_S)
    except ValueError:
        budget = DEFAULT_TURN_BUDGET_S
    raw_wake = os.getenv("JARVIS_WORK_WAKE_INTERVAL_S")
    try:
        wake = DEFAULT_WAKE_INTERVAL_S if raw_wake is None or not raw_wake.strip() else float(raw_wake)
    except ValueError:
        wake = DEFAULT_WAKE_INTERVAL_S
    return {"supersede_stale_replies": supersede,
            "brain_turn_budget_s": budget if budget > 0 else DEFAULT_TURN_BUDGET_S,
            "work_attention_wake_interval_s": wake if wake >= 0 else DEFAULT_WAKE_INTERVAL_S}


#: Borne haute de `JARVIS_SCENE_RESTART_GRACE_S` : au-delà, une étoile morte
#: resterait « état inconnu » plus d'une heure.
MAX_SCENE_RESTART_GRACE_S = 3600.0


def _scene_restart_grace_from_env() -> tuple[float, str | None]:
    """Grâce de redémarrage de la scène (Slice 10) et, si la valeur est refusée, pourquoi.

    `JARVIS_SCENE_RESTART_GRACE_S` (défaut `RESTART_GRACE_S` = 60) : délai
    après le démarrage de Core avant qu'une étoile encore « état inconnu »
    soit interrompue. Réservé à la validation et au diagnostic : sous la
    période de renvoi des producteurs (30 s), un travail vivant serait
    interrompu à tort. Hors de ]0, 3600] ou illisible → défaut, et la raison
    est rendue pour être journalisée.
    """
    from jarvis.core.scene_projector import RESTART_GRACE_S

    raw = os.getenv("JARVIS_SCENE_RESTART_GRACE_S")
    if raw is None or not raw.strip():
        return RESTART_GRACE_S, None
    try:
        value = float(raw)
    except ValueError:
        return RESTART_GRACE_S, f"valeur illisible {raw[:40]!r}"
    if not 0 < value <= MAX_SCENE_RESTART_GRACE_S:
        return RESTART_GRACE_S, f"hors de ]0, {MAX_SCENE_RESTART_GRACE_S:g}] : {value:g}"
    return value, None


def _control_settings(runtime_root: Path) -> dict[str, object]:
    path = runtime_root / "control-center-settings.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _active_timeout_from(overrides: dict[str, object], default: float) -> float:
    """Délai d'activité utile retenu pour Voice, réglages avant environnement.

    "0" (délai désactivé) est une valeur, pas une absence : seul un champ vide
    retombe sur l'environnement. Une valeur invalide écrite à la main dans le
    fichier de réglages retombe elle aussi, plutôt que d'empêcher Voice de
    démarrer.
    """
    from jarvis.domain.errors import ConfigurationError
    from jarvis.v2_config import parse_active_timeout

    raw = overrides.get("active_timeout_s")
    if raw is None or not str(raw).strip():
        return default
    try:
        return parse_active_timeout(raw, name="active_timeout_s")
    except ConfigurationError:
        return default


def _speaker_verifier(overrides: dict[str, object], runtime_root: Path, journal=None):
    """Vérificateur de locuteur à brancher en ombre sur la capture duplex.

    Rien n'est branché — la capture reste exactement celle d'avant — tant que
    la vérification est `off` (défaut), que le réglage est invalide, ou que le
    moteur, son modèle ou le profil du propriétaire manquent (raison
    journalisée). Sinon, le moteur local (`jarvis/runtime/owner_voice.py`)
    observe la capture sans en changer un octet ; en Solo Owner, l'état du
    propriétaire qu'il publie décide seul du barge-in (tâche 05,
    `PersistentVoiceRuntime._barge_in_policy`) et seul ouvre le flux vers le
    fournisseur, que JARVIS parle (tâche 06) ou se taise (tâche 07). Sans
    vérificateur, Solo Owner est refusé à l'activation.
    """
    from jarvis.domain.errors import ConfigurationError
    from jarvis.domain.speaker import SpeakerVerificationMode
    from jarvis.v2_config import parse_conversation_authorization

    try:
        authorization = parse_conversation_authorization(overrides)
    except ConfigurationError:
        return None
    if authorization.verification is SpeakerVerificationMode.OFF:
        return None
    from jarvis.runtime.owner_voice import open_owner_verifier

    try:
        return open_owner_verifier(overrides, runtime_root=runtime_root, journal=journal)
    except Exception as exc:
        # L'ombre ne doit jamais coûter la capture duplex : une erreur ici
        # ferait retomber Voice sur le micro brut.
        if journal is not None:
            journal.emit(
                "voice.owner.unavailable",
                f"Vérificateur de locuteur non branché : {type(exc).__name__}",
                level="warning",
                data={"code": "verifier_open_failed", "error": type(exc).__name__},
            )
        return None


def _idle_speech_detector(overrides: dict[str, object], runtime_root: Path, journal=None):
    """Détecteur de parole d'IDLE (`jarvis/audio/idle_speech.py`) : la parole rouvre la séance GPT-Live.

    Rend `None` quand elle ne doit pas la rouvrir : `JARVIS_IDLE_SPEECH=0`, ou Solo Owner sans
    vérificateur de locuteur (jamais de repli sur la salle ouverte : une voix inconnue ne déclenche
    pas un coût fournisseur). Avec Solo Owner et un vérificateur, seule la voix du propriétaire
    confirme la parole.
    """
    from jarvis.audio.idle_speech import IdleSpeechDetector, VerifierOwnerJudge

    if os.getenv("JARVIS_IDLE_SPEECH", "1").strip().lower() in {"0", "false", "no", "off"}:
        return None
    authorization, authorization_error = _conversation_authorization(overrides, journal)
    judge = None
    if authorization_error is not None:
        return None
    if authorization.owner_enforced:
        verifier = _speaker_verifier(overrides, runtime_root, journal)
        if verifier is None:
            if journal is not None:
                journal.emit(
                    "voice.idle.speech_disabled",
                    "Solo Owner sans vérificateur de locuteur : la parole ne rouvre pas la séance en IDLE",
                    level="warning", data={"code": "idle_speech_needs_owner_verifier"},
                )
            return None
        judge = VerifierOwnerJudge(verifier)
    return IdleSpeechDetector(judge=judge)


def _conversation_authorization(overrides: dict[str, object], journal=None):
    """Autorisation de conversation retenue par Voice, et l'erreur de réglage éventuelle.

    Rend `(autorisation, erreur)`. Un réglage invalide écrit à la main n'est
    ni deviné ni remplacé par la salle ouverte (tâche 07) : l'erreur part au
    runtime, qui refuse chaque activation en disant pourquoi — Voice reste
    lancée, le mot d'éveil aussi, rien n'écoute. L'autorisation rendue alors
    (salle ouverte) ne s'applique jamais.
    """
    from jarvis.domain.errors import ConfigurationError
    from jarvis.domain.speaker import ConversationAuthorization, ConversationAuthorizationError
    from jarvis.v2_config import parse_conversation_authorization

    try:
        return parse_conversation_authorization(overrides), None
    except ConfigurationError as exc:
        error = (
            exc
            if isinstance(exc, ConversationAuthorizationError)
            else ConversationAuthorizationError("conversation_authorization_invalid", str(exc))
        )
        if journal is not None:
            journal.emit(
                "voice.authorization_invalid",
                f"Réglage de conversation invalide : Voice n'écoutera pas tant qu'il n'est pas corrigé. {exc}",
                level="warning",
                data={"code": error.code},
            )
        return ConversationAuthorization(), error


def _announce_calendar_backend(core, runtime_root: Path) -> None:
    """Dire au démarrage si l'agenda est réel ou seulement en mémoire.

    Sans agenda configuré, Core retombe silencieusement sur un stockage en
    mémoire : `calendar_create` réussit, JARVIS annonce le rendez-vous, et rien
    n'apparaît jamais dans un vrai agenda.
    """
    from jarvis.runtime.journal import RuntimeJournal

    storage = core.calendar.storage
    journal = RuntimeJournal(runtime_root)
    if _NATIVE_CALENDAR_EXCLUDED:
        journal.emit("core.calendar.native_excluded",
                     "JARVIS_CALENDAR_PROVIDER=google ignoré : l'agenda Google natif n'est pas offert par cette "
                     "édition (agenda CIRCOE : Circuit Toolbox)", level="warning",
                     data={"edition": core.product_edition.edition.value})
    if storage.get("persisted"):
        journal.emit("calendar.backend", f"Agenda connecté : {storage['backend']}", data=storage)
        return
    journal.emit(
        "calendar.backend",
        "Aucun agenda réel n'est configuré : les rendez-vous ne sont gardés qu'en "
        "mémoire et disparaissent à l'arrêt de Core. Définissez "
        "JARVIS_CALENDAR_PROVIDER=google pour les enregistrer réellement.",
        level="warning",
        data={**storage, "code": "calendar_backend_in_memory"},
    )


def _remotion_sandbox_settings():
    """Écouteur du bac à sable Remotion (Slice 10, `docs/remotion-isolation.md` § 10) : autre adresse (`127.77.0.2`) ET autre
    port que Core et que le Control Center, jamais ouvert avant la première scène Remotion jouée. `embedder_origin` = le Control
    Center, seul autorisé à encadrer le cadre. Réglages : `JARVIS_REMOTION_SANDBOX_HOST`, `JARVIS_REMOTION_SANDBOX_PORT`."""

    from jarvis.runtime.remotion_sandbox_server import DEFAULT_HOST, DEFAULT_PORT, RemotionSandboxSettings
    host = os.getenv("JARVIS_REMOTION_SANDBOX_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST
    port = int(os.getenv("JARVIS_REMOTION_SANDBOX_PORT", str(DEFAULT_PORT)))
    return RemotionSandboxSettings(host=host, port=port, embedder_origin=_control_center_url())


def _remotion_factory():
    """Le moteur Remotion de ce Core (compilateur de la capacité locale + écouteur du bac à sable), injecté : Core n'importe aucun adaptateur."""

    from jarvis.runtime.remotion_composition import safe_remotion_factory
    return safe_remotion_factory(_remotion_sandbox_settings, report=lambda problem: print(f"Remotion engine unavailable: {problem}", file=sys.stderr))


def _local_capability_runner():
    """Runner réel des capacités locales (npm/Node pour Remotion, Slice 04). Construit sans rien exécuter : l'installation
    reste une action explicite (`POST /v1/local-capabilities/{id}/install`), jamais un effet du démarrage de Core."""

    from jarvis.adapters.node_capability_runner import default_remotion_runner
    return default_remotion_runner()


def _local_capability_store(data_root):
    from jarvis.adapters.file_local_capability_store import FileLocalCapabilityStore
    return FileLocalCapabilityStore(Path(data_root).resolve())


def _remotion_studio_runner(data_root):
    """Runner du Studio Remotion OPTIONNEL (Slice 11). Construit sans rien lancer : le Studio ne démarre que sur `POST
    /v1/local-capabilities/remotion/studio/open`. Port imposé par `JARVIS_REMOTION_STUDIO_PORT`, sinon un port libre de boucle locale."""

    from jarvis.adapters.remotion_studio_runner import RemotionStudioRunner
    store = _local_capability_store(data_root)
    return RemotionStudioRunner(lambda: store.runtime_dir("remotion"))


def _upstream_fetcher():
    """Telechargeur HTTPS de l'importeur de modeles Remotion (Slice 18) : jamais appele sans demande explicite de l'utilisateur."""

    from jarvis.adapters.https_upstream_fetcher import HttpsUpstreamFetcher
    return HttpsUpstreamFetcher()


def _upstream_engine():
    """Le jeu de paquets livre (version Remotion, React, empreinte du verrou) : ce que la source importee declare."""

    from jarvis.adapters.remotion_compiler import shipped_engine_pin
    return shipped_engine_pin


def _remotion_import_owners(runtime_root: Path) -> tuple[str, ...]:
    """Liste blanche des proprietaires GitHub dont un modele peut etre importe : `control-center-settings.json`, cle
    `remotion_import.allowed_owners`, relue a chaque import (un reglage change sans redemarrage). Defaut : `remotion-dev`."""

    from jarvis.domain.remotion_upstream import normalise_owners
    block = _control_settings(runtime_root).get("remotion_import")
    return normalise_owners(block.get("allowed_owners") if isinstance(block, dict) else None)


def _remotion_render_runner(data_root):
    """Runner du rendu / export de présentations (Slice 16). Construit sans rien lancer : un rendu ne part que d'une demande explicite
    (`POST /v1/local-capabilities/remotion/render/jobs`), jamais du démarrage ni d'une édition."""

    from jarvis.adapters.remotion_render_runner import RemotionRenderRunner
    store = _local_capability_store(data_root)
    return RemotionRenderRunner(lambda: store.runtime_dir("remotion"))


def _remotion_studio_idle_s():
    """Délai d'inactivité du Studio (`JARVIS_REMOTION_STUDIO_IDLE_S`, secondes, 60 à 86400) ; `None` = défaut (30 min)."""

    raw = os.environ.get("JARVIS_REMOTION_STUDIO_IDLE_S", "").strip()
    try:
        seconds = float(raw) if raw else None
    except ValueError:
        return None  # valeur illisible : le défaut, jamais un Core qui ne démarre pas pour un réglage du Studio
    return seconds if seconds is not None and 60.0 <= seconds <= 86400.0 else None


def _adopt_legacy_data_root(settings):
    """Premier démarrage sur la racine locale (`jarvis/data_root.py`) : reprendre l'ancien `./data` du dépôt (voir `jarvis/data_root.py`).

    Seulement quand `JARVIS_DATA_ROOT` n'est pas fixé. Si une base ancienne ne
    se copie pas proprement, Core tourne encore sur l'ancien dossier pour ce
    démarrage (données intactes et utilisables) et le journal dit pourquoi.
    """
    import dataclasses
    from jarvis.data_root import DATA_ROOT_ENV, LEGACY_DATA_ROOT, LegacyAdoptionError, adopt_legacy_data
    from jarvis.installation import detect_installation
    from jarvis.runtime.journal import RuntimeJournal
    if os.getenv(DATA_ROOT_ENV, "").strip():
        return settings
    # Produit installé : `./data` serait dans le dossier du programme, qui ne porte aucune donnée canonique ; un
    # profil n'est repris que par une demande explicite (`adopt_data_root`, docs/local-data.md › Reprise d'un profil).
    if detect_installation().installed:
        return settings
    journal = RuntimeJournal(settings.runtime_root)
    try:
        report = adopt_legacy_data(settings.data_root, LEGACY_DATA_ROOT)
    except (LegacyAdoptionError, OSError, sqlite3.Error) as exc:
        journal.emit("core.data_root.adoption_failed",
                     "reprise de ./data impossible : Core reste sur l'ancien dossier pour ce démarrage",
                     level="error", data={"legacy": str(LEGACY_DATA_ROOT), "target": str(settings.data_root),
                                          "error": f"{type(exc).__name__}: {exc}"[:500]})
        return dataclasses.replace(settings, data_root=LEGACY_DATA_ROOT)
    if report.adopted_elsewhere:
        journal.emit("core.data_root.followed", "ancien ./data déjà repris ailleurs (dépôt déplacé ?) : Core suit cette racine",
                     level="warning", data=report.to_payload() | {"adopted_elsewhere": report.adopted_elsewhere})
        return dataclasses.replace(settings, data_root=Path(report.adopted_elsewhere))
    if report.adopted or report.skipped:
        journal.emit("core.data_root.adopted", "données de ./data reprises dans la racine locale du PC",
                     level="warning" if report.skipped else "info", data=report.to_payload())
    return settings


def _assistant_welcome(core, assistant_status, journal):
    """La garde d'accueil de ce lancement (`jarvis/core/assistant_welcome.py`), `launch_id` reçu du lanceur ou tiré ici.

    `JARVIS_LAUNCH_ID` illisible : dit au journal, puis un `launch_id` propre à ce processus (l'accueil a lieu quand
    même : seule la garde entre processus Core d'un même lancement est perdue).
    """

    from jarvis.core.assistant_welcome import AssistantWelcome
    from jarvis.domain.symphonia_assistant import LAUNCH_ID_ENV, WireError, new_launch_id, parse_launch_id

    raw = os.environ.get(LAUNCH_ID_ENV, "").strip()
    launch_id, source = None, "process"
    if raw:
        try:
            launch_id, source = parse_launch_id(raw), "env"
        except WireError as exc:
            journal.emit("core.assistant.launch_id_invalid", f"{LAUNCH_ID_ENV} illisible : un launch_id propre à ce Core",
                         level="warning", data={"code": exc.code, "chars": len(raw)})
    launch_id = launch_id or new_launch_id()
    journal.emit("core.assistant.launch", "Lancement de Maestro : accueil du PA attendu une fois",
                 data={"launch_id": launch_id, "launch_id_source": source})
    return AssistantWelcome(brain=core.brain, sessions=core.sessions, assistant_status=assistant_status,
                            launch_id=launch_id, launch_id_source=source, diagnostics=journal,
                            opens_by_voice=getattr(getattr(core.brain, 'backend', None), 'opens_by_voice', None))


#: Modules lourds que Core charge plus loin (SDK `mcp`, session HTTP de la sideband OpenAI) : lus dans un fil à
#: part pendant que le thread principal charge les réglages et monte la mémoire. Rien ne change de ce qui est
#: importé ni de quand c'est utilisé ; seul le temps de lecture du disque se recouvre (Slice 12).
_PREWARM_MODULES = ("aiohttp", "pydantic", "httpx", "starlette", "mcp", "jarvis.adapters.remote_mcp",
                    "jarvis.adapters.openai_live_sideband")


def _prewarm_imports() -> threading.Thread:
    def work() -> None:
        import importlib

        for name in _PREWARM_MODULES:
            try:
                importlib.import_module(name)
            except Exception:  # noqa: BLE001 - un extra absent est dit plus loin, là où il sert
                continue

    thread = threading.Thread(target=work, name="jarvis-core-prewarm", daemon=True)
    thread.start()
    return thread


async def _run_core_v2() -> int:
    boot_t0 = time.monotonic()
    boot_steps: dict[str, float] = {}
    prewarm = _prewarm_imports()

    def boot_step(name: str) -> None:
        boot_steps[name] = round(time.monotonic() - boot_t0, 2)

    from jarvis.adapters.openai_live_sideband import (
        PROVIDER_MAX_SESSION_SECONDS, OpenAILiveSidebandCloser, aiohttp_live_sideband_connector,
    )
    from jarvis.adapters.windows_notifications import NullNotificationDelivery, WindowsNotificationDelivery
    # Slice 09 (partie 2) : captures visuelles de la scène sous runtime/scene-captures/.
    from jarvis.adapters.file_scene_captures import SCENE_CAPTURE_DIR, FileSceneCaptureStore
    # Plugins MCP (Slice 02) : DPAPI CurrentUser sous Windows, sinon coffre indisponible (aucun repli en clair).
    from jarvis.adapters.dpapi_sealer import default_sealer
    from jarvis.core.memory_maintenance import MemoryMaintenanceWorker
    from jarvis.runtime.memory_composition import build_consolidation, build_default_memory_wiring
    from jarvis.runtime.knowledge_wiring import wire_knowledge
    from jarvis.runtime.agent_settings import resolve_agent_execution
    from jarvis.runtime.back_brain_worker import BackBrainJobWorker
    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.protocol.server import LocalProtocolServer
    from jarvis.runtime.journal import RuntimeJournal
    from jarvis.runtime import credentials as creds
    from jarvis.v2_config import V2Settings
    # Édition produit (`docs/product-edition.md`) : valeur illisible = Core ne démarre pas (ConfigurationError).
    from jarvis.runtime.product_edition_env import process_edition
    from jarvis.data_root import installation_diagnostics
    settings = _adopt_legacy_data_root(V2Settings.load())
    product_edition = process_edition()
    # Cerveau principal (mode local ou assistant Symphonia) : résolu avant tout effet de bord, pour qu'un mode refusé
    # (`AssistantModeError`, sortie 2) n'écrive ni jeton ni journal de démarrage.
    brain_backend = _brain_backend_from_env()
    # Même résolveur, même environnement que `_brain_backend_from_env` : le serveur de Core refuse la route Back Brain
    # en mode assistant (docs/symphonia-assistant-mode.md § 3).
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode
    assistant_mode = resolve_assistant_mode(environ=os.environ)
    # Racines de ce démarrage, sans chemin absolu (docs/local-data.md › Diagnostics) : journal et `/v1/health`.
    installation = installation_diagnostics(settings.data_root, settings.runtime_root)
    # Runtimes privés du paquet (docs/windows-packaging.md) : présence et versions, sans hachage ni chemin absolu.
    from jarvis.private_runtime import diagnostics as runtime_diagnostics, runtime_reserve
    installation["runtimes"] = runtime_diagnostics()
    # Runtimes du paquet absents ou altérés : l'événement passe en erreur (journal d'erreurs), Core démarre quand même
    # et `/v1/health` porte la même réserve (`status` = `degraded`). La réparation relève de la Slice 07.
    runtime_problem = runtime_reserve(installation["runtimes"])
    RuntimeJournal(settings.runtime_root).emit(
        "core.installation",
        "racines de données et runtime de ce démarrage" if runtime_problem is None
        else f"installation à réparer : {runtime_problem}",
        level="info" if runtime_problem is None else "error",
        data=installation | {"edition": product_edition.edition.value})
    boot_step("installation")
    token = generate_session_token()
    _write_session_token(settings.token_file, token)
    delivery = WindowsNotificationDelivery() if os.name == "nt" and os.getenv("JARVIS_WINDOWS_NOTIFICATIONS", "0") in {"1", "true", "yes"} else NullNotificationDelivery()
    agent_execution = resolve_agent_execution(
        _control_settings(settings.runtime_root), cwd=ROOT, runtime_root=settings.runtime_root)
    # Mémoire à long terme (handoff jarvis-memory-intelligence-knowledge, Slice 05) : construite **une fois** ici.
    # Un seul magasin canonique par processus : Core (rappel, routes `/v1/memory/*`) et le worker de maintenance
    # le partagent, donc une promotion (Slice 02) atteint l'index dérivé. Une racine illisible ne bloque pas
    # Core : le bloc `memory` de chaque tour est alors dégradé, et le worker n'est pas monté.
    memory = build_default_memory_wiring(
        settings.data_root, settings.runtime_root / "control-center-settings.json",
        diagnostics=RuntimeJournal(settings.runtime_root))
    # Slice 09 : Wiki + Skills, résolveur de loadouts, instantané du hook (réécrit si ça change).
    wire_knowledge(memory, settings.data_root, settings.runtime_root, diagnostics=RuntimeJournal(settings.runtime_root))
    boot_step("memory_wiring")
    workers = {"back_brain": BackBrainJobWorker(lambda: agent_execution)}
    if memory.store is not None:
        # Slice 04 : le pipeline de consolidation (candidats) est injecté dans le worker et les routes de revue.
        consolidation = build_consolidation(
            memory, settings.data_root / "memory", agent_execution=lambda: agent_execution,
            control_settings=lambda: _control_settings(settings.runtime_root), diagnostics=RuntimeJournal(settings.runtime_root))
        workers["memory_maintenance"] = MemoryMaintenanceWorker(settings.data_root / "memory", memory.store, consolidation)
    # Le journal runtime sert de puits de diagnostic à Core : sans lui, l'éviction
    # d'un abonné saturé du bus resterait invisible en production (Décision 25).
    openai_key = creds.secret_for(_control_settings(settings.runtime_root), "openai")
    live_closer = (OpenAILiveSidebandCloser(aiohttp_live_sideband_connector(openai_key))
                   if openai_key else None)
    scene_grace_s, scene_grace_error = _scene_restart_grace_from_env()
    if scene_grace_error is not None:
        RuntimeJournal(settings.runtime_root).emit(
            "core.scene.restart_grace_invalid",
            "JARVIS_SCENE_RESTART_GRACE_S refusée : grâce par défaut",
            level="warning", data={"error": scene_grace_error, "grace_s": scene_grace_s},
        )
    # Plugins MCP (Slice 03) : connecteur injecté, import gardé (extra `mcp` absent ⇒ None).
    mcp_loopback = _mcp_allow_loopback_http()
    core = JarvisCoreApplication(live_owner_process_alive=ref_alive, data_root=settings.data_root, timezone=settings.timezone, calendar_backend=_calendar_backend_from_env(), drive_backend=_drive_backend_from_env(), brain_backend=brain_backend, notification_delivery=delivery, workers=workers, diagnostics=RuntimeJournal(settings.runtime_root), live_sideband_closer=live_closer, live_provider_max_session_s=PROVIDER_MAX_SESSION_SECONDS, scene_restart_grace_s=scene_grace_s, file_change_notifier_factory=FileChangeNotifier, scene_capture_store=FileSceneCaptureStore(settings.runtime_root / SCENE_CAPTURE_DIR), sealer=default_sealer(), connector=_mcp_connector(mcp_loopback, RuntimeJournal(settings.runtime_root)), mcp_allow_loopback_http=mcp_loopback, memory=memory, local_capability_runner=_local_capability_runner(), local_capability_store=_local_capability_store(settings.data_root), remotion=_remotion_factory(), remotion_studio_runner=_remotion_studio_runner(settings.data_root), remotion_studio_idle_s=_remotion_studio_idle_s(), remotion_render_runner=_remotion_render_runner(settings.data_root), upstream_fetcher=_upstream_fetcher(), upstream_engine=_upstream_engine(), remotion_import_owners=lambda: _remotion_import_owners(settings.runtime_root), agenda_settings=lambda: load_agenda_settings(_control_settings(settings.runtime_root)), **_audio_recording_from_env(settings.runtime_root), **_brain_availability_from_env(), product_edition=product_edition, connectors_needing_authorization=frozenset(_GOOGLE_AUTHORIZATION_REQUIRED))
    # Mode assistant Symphonia (docs/symphonia-assistant-mode.md §§ 4, 8) : deux capacités optionnelles du backend,
    # sondées comme `next_notices`. La connexion s'établit au démarrage de Core ; son état est le bloc `assistant`
    # de `/v1/health`. Le backend du Control Center n'en a aucune : `/v1/health` y dit `{"mode": "local"}`.
    assistant_status = getattr(brain_backend, "assistant_status", None)
    assistant_status = assistant_status if callable(assistant_status) else None
    start_brain_connection = getattr(brain_backend, "start_connection", None)
    # Accueil de lancement (§ 9.5, Slice 03 maestro-hands-welcome-open-pages) : en mode assistant seulement.
    assistant_welcome = (_assistant_welcome(core, assistant_status, RuntimeJournal(settings.runtime_root))
                         if assistant_mode.is_symphonia and assistant_status is not None else None)
    # Rôles des cerveaux de Symphonia pour le graphe de Maestro (maestro-brains-v1 Slice 06) : sur la connexion
    # authentifiée du backend, en mode assistant seulement (`/v1/maestro/brains*`, relayées par le Control Center).
    brain_connection = getattr(brain_backend, "connection", None)
    maestro_brains = None
    if assistant_mode.is_symphonia and brain_connection is not None and callable(getattr(brain_connection, "call", None)):
        from jarvis.adapters.symphonia_brain_roles import SymphoniaBrainRoles
        maestro_brains = SymphoniaBrainRoles(brain_connection, journal=RuntimeJournal(settings.runtime_root))
    # Identité de Maestro : possédée par Symphonia, relayée par Core à Voice et au Control Center ; les anciennes valeurs
    # locales sont reprises ici à la connexion (`docs/voice-profiles.md` § 3.1).
    maestro_identity = None
    if maestro_brains is not None:
        from jarvis.adapters.symphonia_identity import SymphoniaIdentity
        from jarvis.runtime.maestro_identity_local import LocalIdentityStore
        maestro_identity = SymphoniaIdentity(brain_connection, LocalIdentityStore(settings.runtime_root),
                                             journal=RuntimeJournal(settings.runtime_root))
    boot_step("core_built")
    server = LocalProtocolServer(core, host=settings.core_host, port=settings.core_port, token=token,
                                 installation=installation, assistant_status=assistant_status,
                                 assistant_mode=assistant_mode, assistant_welcome=assistant_welcome,
                                 maestro_brains=maestro_brains, maestro_identity=maestro_identity)
    # Tool Brain (handoff jarvis-tool-brain-ui-orchestrator, Slice 5) : `JARVIS_TOOL_BRAIN=shadow` l'observe et
    # l'enregistre sans rien exécuter ; `off` (défaut) ne construit rien. Le cerveau principal n'est pas touché.
    from jarvis.runtime.tool_brain_wiring import build_tool_brain
    tool_brain = build_tool_brain(core, control_settings=lambda: _control_settings(settings.runtime_root), cwd=ROOT,
                                  runtime_root=settings.runtime_root, diagnostics=RuntimeJournal(settings.runtime_root))
    _announce_calendar_backend(core, settings.runtime_root)
    RuntimeJournal(settings.runtime_root).emit(
        "brain.backend", "Cerveau relié à l'agent du Control Center" if assistant_status is None
        else "Cerveau relié à l'Assistant personnel de Symphonia", data={"url": brain_backend.base_url})
    identity_migration: asyncio.Task | None = None
    try:
        await core.start()
        if callable(start_brain_connection):
            await start_brain_connection()
        if maestro_identity is not None:
            identity_migration = asyncio.create_task(maestro_identity.migrate_when_connected(),
                                                     name="jarvis-maestro-identity-migration")
        boot_step("core_started")
        await server.start()
        boot_step("port_open")
        RuntimeJournal(settings.runtime_root).emit(
            "core.boot.timeline", "Étapes du démarrage de Core (secondes depuis le début du processus Core)",
            data={**boot_steps, "prewarm_alive": prewarm.is_alive()})
        if tool_brain is not None:
            tool_brain[0].start(); tool_brain[1].start()
        print(f"Maestro Core v0.2 ready on http://{settings.core_host}:{settings.core_port}")
        # Lancé par le lanceur du produit : « Quitter JARVIS » demande l'arrêt par fichier, et Core sort par ce
        # `finally` (docs/product-install.md › Launcher). Sans la variable : attente comme avant.
        from jarvis.runtime.stop_request import run_until_stop_requested, stop_request_path
        if await run_until_stop_requested(core.wait(), stop_request_path()):
            RuntimeJournal(settings.runtime_root).emit("core.stop_requested", "Arrêt propre demandé par le lanceur")
    finally:
        # Le backend est fermé après Core : `core.stop()` annule d'abord les
        # tâches cerveau, qui tiennent encore la session HTTP à cet instant.
        if tool_brain is not None:
            await tool_brain[1].close(); await tool_brain[0].close()
        if identity_migration is not None:
            identity_migration.cancel()
            await asyncio.gather(identity_migration, return_exceptions=True)
        await server.stop(); await core.stop(); await brain_backend.close(); settings.token_file.unlink(missing_ok=True)
    return 0


#: Modèle de transcription de la voie ambiante quand les réglages n'en nomment
#: aucun. Le même défaut que la surface Realtime emploie déjà.
DEFAULT_AMBIENT_TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"


def _presentation_composition(
    *,
    settings,
    overrides,
    journal,
    stack,
    api_key: str,
    wake_key: str,
    manual_key: str,
    audio_input_device,
    behaving_mode,
    timeline=None,
    core=None,
):
    """Ce qu'il faut pour qu'une séance PRESENTATION puisse s'ouvrir.

    Construit, jamais démarré : rien ici n'ouvre un micro, ne lance un
    sous-agent ni ne joint Core. La séance est composée à l'entrée en
    PRESENTATION et retirée à la sortie (`PresentationCoordinator`), parce que
    D15 interdit qu'un changement de mode redémarre Voice.

    Deux moitiés peuvent manquer, et chacune se dit :

    - **la transcription ambiante**, quand la pile vocale n'est pas OpenAI. La
      clé disponible ici est celle du fournisseur de la pile ; Gemini Live n'en
      a pas qui sache transcrire un WAV. La lane est construite quand même, avec
      un transcripteur qui lève : elle devient **sourde** et le dit dans ses
      compteurs, au lieu de disparaître sans laisser de trace ;
    - **l'exécutant de préparation**, quand le CLI d'agent n'est pas Claude.
      `--tools` et le profil restreint sont des arguments du CLI Claude ; Codex
      n'a pas d'équivalent, et `back_brain_worker` refuse déjà le spéculatif
      pour la même raison.
    """

    from jarvis.domain.presentation_speculative import resolve_pool_settings
    from jarvis.runtime.agent_settings import resolve_agent_execution
    from jarvis.runtime.presentation_runtime import PresentationComposition
    from jarvis.runtime import voice_stack

    # Les blocages sont **portés**, pas journalisés ici : ce code tourne à
    # chaque démarrage de Voice, y compris pour un opérateur qui restera en
    # SIMPLE. Deux `warning` par lancement pour une fonctionnalité qu'il
    # n'emploie pas est une régression de SIMPLE, que D14 interdit. Le
    # contrôleur les dit une fois, à la première entrée en PRESENTATION.
    blockers: list[tuple[str, str]] = []
    transcriber = None
    if stack.credential_provider == "openai" and api_key:
        from jarvis.adapters.openai_transcription import OpenAITranscriptionBackend

        model = str(voice_stack.settings_for(overrides, stack.id).get("transcription_model") or "").strip()
        transcriber = OpenAITranscriptionBackend(
            api_key=api_key, model=model or DEFAULT_AMBIENT_TRANSCRIPTION_MODEL,
        )
    else:
        blockers.append((
            "presentation_transcription_unavailable",
            f"La pile « {stack.label} » n'offre pas de transcription pour la voie ambiante : "
            "PRESENTATION restera attentive à l'adresse explicite, sourde à la salle.",
        ))

    execution = resolve_agent_execution(overrides, cwd=ROOT, runtime_root=settings.runtime_root)
    agent_factory = None
    if execution.agent_cli == "claude":
        # S6 rework 2 : `cwd` est **obligatoire**. C'est le dossier vide du
        # travail (`PreparationWorkspace`), jamais `execution.cwd` — la racine
        # du dépôt porte `.env` et le jeton de Core, et `WebFetch` est permis.
        def agent_factory(tools: tuple[str, ...], cwd: Path):
            from jarvis.runtime.claude_local import ClaudeLocalAgent

            return ClaudeLocalAgent(
                runtime_root=settings.runtime_root,
                cwd=Path(cwd),
                command=execution.command,
                model=execution.model,
                execution_profile="presentation_preparation",
                prompt_overrides=execution.prompt_overrides,
                allowed_tools=tools,
            )
    else:
        blockers.append((
            "presentation_runner_unavailable",
            f"Le CLI d'agent « {execution.agent_cli} » n'offre pas de profil restreint outillé : "
            "aucune préparation spéculative ne sera lancée.",
        ))

    def scene_tools_factory():
        from jarvis.runtime.display_mcp import SceneDisplayTools, scene_gate_reader
        from jarvis.runtime.scene_view import CoreSceneTransport

        return SceneDisplayTools(
            CoreSceneTransport(host=settings.core_host, port=settings.core_port,
                               token_file=settings.token_file),
            journal=journal,
            scene_gate=scene_gate_reader(settings.runtime_root),
        )

    # Bassin de préparation : réglage avant défaut. Une valeur écrite à la main
    # et illégale ne bloque ni Voice ni PRESENTATION — les deux clés retombent
    # sur leurs défauts —, mais elle se dit **une** fois, ici : contrairement
    # aux blocages ci-dessus, c'est une faute de l'opérateur, pas une absence.
    pool = resolve_pool_settings(overrides)
    if pool.invalid_keys:
        journal.emit(
            "presentation.speculative.pool_setting_invalid",
            "Réglage du bassin de préparation illisible ou incohérent : "
            f"{', '.join(pool.invalid_keys)}. Défauts retenus : bassin {pool.pool}, "
            f"dont {pool.reserved} place(s) réservée(s) à l'explicite.",
            level="warning",
            data={"code": "presentation_speculative_pool_invalid",
                  "keys": list(pool.invalid_keys), "pool": pool.pool, "reserved": pool.reserved},
        )

    # Bloc `wake_word` : lu une fois, tolérant (un bloc abîmé donne les défauts,
    # donc `enabled=false`, et se dit une fois). Lu ici, jamais dans l'adaptateur.
    from jarvis.runtime import wake_word_settings

    wake_word = wake_word_settings.load(overrides)
    wake_problems = wake_word_settings.inspect(overrides)["problems"]
    if wake_problems:
        journal.emit(
            "presentation.wake_word.settings_invalid",
            "Réglages du mot d'éveil illisibles : défauts sûrs appliqués (mot d'éveil désactivé). "
            # Champs et codes stables seulement : jamais la valeur lue dans le fichier.
            + "; ".join(f"{problem.get('field')}: {problem.get('code')}" for problem in wake_problems),
            level="warning",
            data={"code": "wake_word_settings_invalid",
                  "problems": [str(problem.get("code")) for problem in wake_problems]},
        )

    return PresentationComposition(
        runtime_root=settings.runtime_root,
        cwd=execution.cwd,
        journal=journal,
        # Lu **paresseusement** : le mode bouge à chaud, et une valeur figée
        # ici servirait celui du démarrage jusqu'au prochain redémarrage.
        mode=behaving_mode,
        manual_key=manual_key,
        keyword=os.getenv("JARVIS_WAKE_KEYWORD", "jarvis"),
        wake_access_key=wake_key or "",
        wake_word=wake_word,
        device=audio_input_device,
        sample_rate=stack.input_sample_rate,
        transcriber=transcriber,
        scene_tools_factory=scene_tools_factory,
        agent_factory=agent_factory,
        blockers=tuple(blockers),
        speculative_pool=pool.pool,
        reserved_explicit_slots=pool.reserved,
        # Hors du dépôt, sous la racine de données de l'instance : un dossier
        # vide par travail de préparation (S6 rework 2).
        preparation_root=_presentation_preparation_root(settings),
        # Slice 10 : chaque séance raconte ses préparations et ses points
        # d'attention dans la ligne de temps canonique.
        timeline=timeline,
        # Slice 13 : le suiveur de cues du Studio tire l'ensemble armé de Core et lui rapporte `cue_satisfied`.
        cue_core=core,
    )


def _presentation_preparation_root(settings) -> Path:
    """`<data_root>/presentation/prep` : la racine des dossiers de travail des préparations.

    `settings.data_root` est la racine résolue par `resolve_data_root`
    (`jarvis/data_root.py`) ; à défaut, la même fonction répond. Jamais
    `./data` ni le dépôt.
    """

    from jarvis.data_root import resolve_data_root

    data_root = getattr(settings, "data_root", None)
    return Path(data_root if data_root is not None else resolve_data_root()) / "presentation" / "prep"


async def _run_voice_v2() -> int:
    from jarvis.adapters.gemini_live import GeminiLiveSession
    from jarvis.runtime.realtime_frontend_session import RealtimeFrontendSession
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    from jarvis.adapters.wakeword_composite import CompositeWakeWordBackend
    from jarvis.adapters.wakeword_keyboard import KeyboardWakeWordBackend
    from jarvis.protocol.client import LocalCoreClient
    from jarvis.runtime import credentials as creds, realtime_tools, shortcuts as shortcut_registry, voice_stack
    from jarvis.runtime.audio_devices import normalize_device_id
    from jarvis.runtime.claude_gateway import ClaudeGateway
    from jarvis.runtime.journal import RuntimeJournal
    from jarvis.runtime.realtime_tools import REALTIME_TOOLS
    # Édition `presentation` : pas d'outils `calendar_*` (agenda natif hors produit, Slice 05).
    REALTIME_TOOLS = realtime_tools.for_edition(REALTIME_TOOLS,  # noqa: N806 - même nom que le catalogue filtré
                                                native_calendar=realtime_tools.edition_offers_native_calendar())
    from jarvis.runtime.visual_signals import VisualSignalBus
    from jarvis.runtime.voice_v2 import PersistentVoiceRuntime
    from jarvis.runtime.voice_switch import VoiceSwitchBus, VoiceSwitchCoordinator
    from jarvis.domain.errors import ConfigurationError
    from jarvis.v2_config import (DEFAULT_REFLEX_DELAY_MS, REFLEX_DELAY_SETTING, REFLEX_ENABLED_SETTING,
                                 V2Settings, VoiceArchitecture, parse_voice_arch,
                                 recommended_realtime_model, reflex_delay_s, reflex_enabled,
                                 reflex_max_output_tokens, reflex_requires_confirmed_work,
                                 voice_trace_text_enabled)
    from jarvis.runtime.voice_composition import resolve_voice_composition
    from jarvis.domain.voice_architecture import DuplexVoiceConfig, FrontBrainVoiceConfig, VoiceConfigError
    settings = V2Settings.load()
    signals = VisualSignalBus(settings.runtime_root)
    signals.offline()
    switch_bus = VoiceSwitchBus(settings.runtime_root)
    overrides = _control_settings(settings.runtime_root)
    # Cycle de vie produit (docs/voice-lifecycle.md) : « voix coupée » est un choix persisté de l'utilisateur. Voice
    # ne démarre pas, n'ouvre ni micro ni écouteur de réveil, et sort proprement (code 0) ; le lanceur ne la relance pas.
    from jarvis.runtime import voice_lifecycle
    preference, problem = voice_lifecycle.inspect_preference(overrides)
    if not voice_lifecycle.voice_allowed(preference):
        from jarvis.runtime.journal import RuntimeJournal
        unreadable = preference == voice_lifecycle.PREFERENCE_UNREADABLE
        RuntimeJournal(settings.runtime_root).emit(
            "voice.lifecycle.start_refused_off",
            "Choix de voix illisible : Voice ne démarre pas" if unreadable
            else "Voix coupée par l'utilisateur : Voice ne démarre pas",
            level="warning" if unreadable else "info",
            data={"code": voice_lifecycle.VOICE_PREFERENCE_UNREADABLE if unreadable else voice_lifecycle.VOICE_OFF,
                  "problem": problem})
        print("Choix de voix illisible : Voice ne démarre pas (rallumez la voix dans Maestro)." if unreadable
              else "Voix coupée dans Maestro (Réglages ou roue Maestro) : Voice ne démarre pas.")
        return 0
    from jarvis.runtime.prompt_overrides import prompt_override_document
    prompt_overrides = prompt_override_document(overrides)
    # L'architecture choisie dans le Control Center passe devant
    # JARVIS_VOICE_ARCH. Laissée vide, la variable puis `default_voice_arch()`
    # décident, exactement comme avant que le réglage n'existe.
    arch_override = str(overrides.get("voice_arch") or "").strip()
    # Mode assistant Symphonia (`docs/symphonia-assistant-mode.md` § 3, D04 révisée) : un seul cerveau de fond, le PA
    # par Core. La composition ci-dessous est Duplex GPT-Live (réflexes, délégation de tout le reste au PA) ou, en
    # retour arrière, `continuous_brain` (`assistant_voice_composition`), sans délégation Back Brain
    # (`resolve_voice_composition`), quel que soit le choix enregistré ou `JARVIS_VOICE_ARCH` ; le mode est relu ici
    # par le même résolveur, pour le dire.
    from jarvis.runtime.assistant_containment import (
        ASSISTANT_VOICE_COMPOSITION_SETTING, CONTAINED_VOICE_ARCH, VOICE_STACK_REFUSED, process_assistant_mode,
    )
    assistant_mode = process_assistant_mode()
    try:
        composition = resolve_voice_composition(overrides)
        direct_conversation = composition.direct_conversation
        compatibility = composition.selection.compatibility
        operational_architecture = (
            compatibility.execution_mode
            if compatibility is not None
            else composition.selection.config.architecture.value
        )
        voice_arch = (VoiceArchitecture.LEGACY if direct_conversation else
                      parse_voice_arch(operational_architecture))
    except (ConfigurationError, VoiceConfigError) as exc:
        switch_bus.mark_pending_restart_failed(code="replacement_configuration_invalid")
        raise RuntimeError(
            f"Architecture vocale inconnue ou configuration invalide dans les réglages du Control Center : « {arch_override} ». "
            "Choisissez-la de nouveau dans Réglages › Avancé & Diagnostics › Architecture & compatibilité, puis relancez Voice."
        ) from exc
    arch_source = "settings" if arch_override else ("env" if os.getenv("JARVIS_VOICE_ARCH", "").strip() else "default")
    if assistant_mode.is_symphonia:
        assistant_config = composition.selection.config
        duplex_to_core = (isinstance(assistant_config, DuplexVoiceConfig) and assistant_config.brain_orchestration
                          and assistant_config.client_delegation and composition.assistant_mode
                          and not composition.back_brain_delegation)
        continuous_to_core = (not direct_conversation and voice_arch is VoiceArchitecture.CONTINUOUS_BRAIN
                              and not composition.back_brain_delegation)
        if not (duplex_to_core or continuous_to_core):
            # Invariant de `resolve_voice_composition` : jamais atteint ; dit plutôt que de laisser un modèle local répondre.
            raise RuntimeError("Mode assistant Symphonia : la voix doit tourner en Duplex GPT-Live délégant au PA, ou "
                               f"en continuous_brain ; composition refusée ({operational_architecture}).")
        arch_source = "assistant_mode"
        RuntimeJournal(settings.runtime_root).emit(
            "voice.assistant_mode.contained",
            "Mode assistant Symphonia : voix Duplex GPT-Live, réflexes seulement, tout le reste délégué au PA par Core"
            if duplex_to_core else
            "Mode assistant Symphonia : voix en continuous_brain, chaque tour complet part à Core (aucun outil, "
            "aucune délégation, aucune passerelle vers l'agent local)",
            data={"composition": composition.assistant_composition,
                  "arch": operational_architecture if duplex_to_core else CONTAINED_VOICE_ARCH,
                  "live_model": assistant_config.conversation_model.model_id if duplex_to_core else None,
                  "brain_orchestration": True if duplex_to_core else None,
                  "back_brain_delegation": composition.back_brain_delegation,
                  "configuration_id": composition.configuration_id,
                  "stored_composition": overrides.get(ASSISTANT_VOICE_COMPOSITION_SETTING),
                  "stored_arch": arch_override or None,
                  "stored_architecture": "voice_architecture" in overrides,
                  "env_arch": os.getenv("JARVIS_VOICE_ARCH", "").strip() or None,
                  "symphonia_origin": assistant_mode.symphonia_origin})
        if composition.stack_id == voice_stack.GEMINI_LIVE.id:
            # Le refus du mode continu (Décision 21), dit AVANT d'ouvrir quoi que ce soit et sans la porte de sortie
            # « legacy », qui n'existe pas dans ce mode.
            RuntimeJournal(settings.runtime_root).emit(
                "voice.assistant_mode.stack_refused", "Gemini Live refusée en mode assistant Symphonia",
                level="error", data={"code": VOICE_STACK_REFUSED, "stack": composition.stack_id})
            switch_bus.mark_pending_restart_failed(code=VOICE_STACK_REFUSED)
            raise RuntimeError(
                "Mode assistant Symphonia : la voix exige la pile OpenAI Realtime (Gemini Live ne sait pas "
                "interrompre sa sortie audio, elle parlerait par-dessus l'assistant). Choisissez OpenAI Realtime "
                "(pile de compatibilité) dans Réglages › Avancé & Diagnostics › Architecture & compatibilité, puis "
                f"relancez Voice. [{VOICE_STACK_REFUSED}]"
            )
    if not settings.token_file.exists():
        switch_bus.mark_pending_restart_failed(code="core_token_missing")
        raise RuntimeError("Core session token is missing; start `jarvis core` first")
    token = settings.token_file.read_text(encoding="utf-8").strip()
    stack = voice_stack.stack_spec(composition.stack_id)
    stack_values = voice_stack.settings_for(overrides, stack.id)
    api_key = creds.secret_for(overrides, stack.credential_provider)
    if not api_key:
        provider = creds.provider_spec(stack.credential_provider)
        env_names = " ou ".join(provider.env) or "la variable du fournisseur"
        switch_bus.mark_pending_restart_failed(code="replacement_credentials_missing")
        raise RuntimeError(
            f"La pile vocale « {stack.label} » a besoin d'une clé {provider.label}. "
            f"Ajoutez-la dans {settings_destination('connections', 'providers')} du Control Center, "
            f"ou définissez {env_names} dans le .env du projet, puis relancez Voice."
        )
    core = LocalCoreClient(host=settings.core_host, port=settings.core_port, token=token)
    health = await core.health()
    if not health.get("ready"):
        switch_bus.mark_pending_restart_failed(code="core_not_ready")
        await core.close(); raise RuntimeError(f"Core is not ready: {health}")

    manual_key = shortcut_registry.current(overrides)["wake_toggle"]
    input_raw = overrides.get("audio_input_device") if "audio_input_device" in overrides else os.getenv("JARVIS_AUDIO_INPUT_DEVICE", "")
    output_raw = overrides.get("audio_output_device") if "audio_output_device" in overrides else os.getenv("JARVIS_AUDIO_OUTPUT_DEVICE", "")
    audio_input_device = normalize_device_id(input_raw)
    audio_output_device = normalize_device_id(output_raw)
    wake_key = creds.secret_for(overrides, "porcupine")
    active_timeout = _active_timeout_from(overrides, settings.active_timeout_s)
    if isinstance(composition.selection.config, DuplexVoiceConfig):
        # GPT-Live owns a separately validated billing-idle contract.  The
        # legacy value may legitimately be zero and must never disable it.
        active_timeout = composition.selection.config.idle_timeout_s
    # Maestro (mode assistant) : UN minuteur de veille, cinq minutes par défaut, mesuré depuis le dernier mot de la
    # personne ou de Maestro. Il ferme la séance ET borne la fenêtre où la personne n'a pas à redire « Maestro » : les
    # deux horloges ne divergent plus (cartes du 7 décembre 2026, docs/voice-lifecycle.md). Hors mode assistant, rien
    # ne change : délai réglé et fenêtre de 30 s.
    engagement_window_s = 30.0
    if assistant_mode.is_symphonia:
        from jarvis.runtime.assistant_containment import (
            MAESTRO_SLEEP_TIMEOUT_S, live_session_close_after, maestro_sleep_timeout,
        )
        sleep_after_s = maestro_sleep_timeout(overrides)
        live_config = composition.selection.config if isinstance(composition.selection.config, DuplexVoiceConfig) else None
        # Duplex : GPT-Live sur WebSocket n'a pas de veille, la séance ouverte est facturée en actif. Le minuteur de
        # Maestro remplace l'IDLE Duplex, mais « jamais » ne vaut pas pour elle (`live_session_close_after`).
        active_timeout = live_session_close_after(sleep_after_s) if live_config is not None else sleep_after_s
        engagement_window_s = active_timeout if active_timeout > 0 else MAESTRO_SLEEP_TIMEOUT_S
        # `journal` (plus bas) n'existe pas encore ici : un journal de la même racine, comme les lignes du dessus.
        RuntimeJournal(settings.runtime_root).emit(
            "voice.assistant_mode.sleep_timer", "Minuteur de veille de Maestro",
            data={"sleep_after_s": sleep_after_s, "session_close_after_s": active_timeout,
                  "engagement_window_s": engagement_window_s, "composition": composition.assistant_composition,
                  "replaced_live_idle_timeout_s": live_config.idle_timeout_s if live_config is not None else None,
                  "live_standby": False if live_config is not None else None,
                  "capped_never": live_config is not None and sleep_after_s <= 0})

    # Une voix vide enregistree (possible si le champ a ete vide a la main)
    # ferait refuser la session par le fournisseur : on retombe sur le defaut
    # declare par la pile, pas sur une chaine vide.
    realtime_voice = str(stack_values.get("voice") or "").strip() or str(stack.defaults().get("voice") or "")
    auto_turn = str(stack_values.get("turn_mode") or "auto").strip().lower() != "manual"
    if direct_conversation and not isinstance(composition.selection.config, DuplexVoiceConfig) and not auto_turn:
        raise ConfigurationError("Simple and Front Brain currently require automatic input segmentation")
    # Un modèle laissé vide dans les réglages veut dire « celui de la config » :
    # OPENAI_REALTIME_MODEL côté OpenAI. Gemini Live n'a pas de défaut connu.
    realtime_model = str(stack_values.get("model") or "").strip()
    if direct_conversation:
        config = composition.selection.config
        realtime_model = (config.reflex_model if isinstance(config, FrontBrainVoiceConfig) else config.conversation_model).model_id
    # Une seule lecture de l'architecture pour la surface : elle choisit à la
    # fois le jeu de règles et le catalogue d'outils, et les deux doivent dire la
    # même chose au modèle.
    continuous_brain = voice_arch is VoiceArchitecture.CONTINUOUS_BRAIN and not direct_conversation
    continuous_capture = continuous_brain or direct_conversation
    effective_model = realtime_model
    live_voices = None  # Duplex seulement (plus bas) : la voix GPT-Live et sa reprise

    if stack.id == voice_stack.GEMINI_LIVE.id:
        if continuous_brain:
            # Décision 21 : Gemini reste sur le chemin legacy. Il n'implémente ni
            # le port de contrôle de sortie ni les règles de surface du mode
            # continu ; le laisser démarrer donnerait une voix qui commente le
            # travail du cerveau sans pouvoir être interrompue.
            raise RuntimeError(
                "La pile Gemini Live ne prend pas en charge l'architecture continuous_brain. "
                "Choisissez la pile OpenAI Realtime dans les réglages, ou repassez l'architecture "
                "sur « Un tour par appui » (Réglages › Avancé & Diagnostics › Architecture & compatibilité, ou JARVIS_VOICE_ARCH=legacy)."
            )
        if not realtime_model:
            raise RuntimeError(
                "Choisissez un modèle Gemini Live dans les réglages : Google ne définit pas "
                "de modèle Live par défaut."
            )

        async def realtime_factory(context: dict[str, object]):
            from jarvis.domain.prompt_registry import PromptTarget
            from jarvis.runtime.prompt_runtime import prompt_channel, prompt_evidence, resolve_prompt
            resolution = resolve_prompt(
                PromptTarget("conversation", "simple", "google", realtime_model, "legacy", "session"),
                overrides=prompt_overrides,
                variables={"context": context},
            )
            session = await GeminiLiveSession.connect(
                api_key=api_key,
                model=realtime_model,
                voice=realtime_voice,
                context=context,
                tools=REALTIME_TOOLS,
                instructions_override=prompt_channel(resolution, "session.instructions"),
                prompt_evidence=prompt_evidence(resolution, application="sent", channel="session.instructions"),
                auto_turn=auto_turn,
                input_transcription=bool(stack_values.get("input_transcription", True)),
                output_transcription=bool(stack_values.get("output_transcription", True)),
                start_sensitivity=str(stack_values.get("vad_start_sensitivity") or "LOW"),
                end_sensitivity=str(stack_values.get("vad_end_sensitivity") or "LOW"),
                prefix_padding_ms=int(stack_values.get("vad_prefix_padding_ms") or 300),
                silence_duration_ms=int(stack_values.get("vad_silence_duration_ms") or 1500),
            )
            journal.emit("voice.prompt", "Prompt application recorded", data=session.prompt_applications[0])
            return session
    else:
        # Sans OPENAI_REALTIME_MODEL, le modèle conseillé suit l'architecture
        # effective, et non celle que l'environnement seul aurait retenue.
        default_model = (
            settings.realtime_model
            if os.getenv("OPENAI_REALTIME_MODEL") is not None
            else recommended_realtime_model(voice_arch)
        )
        openai_model = realtime_model or default_model
        effective_model = openai_model
        from jarvis.runtime.back_brain_delegation import conversation_tools
        surface_tools = conversation_tools() if direct_conversation else realtime_tools.for_edition(
            realtime_tools.tools_for(continuous_brain=continuous_brain),
            native_calendar=realtime_tools.edition_offers_native_calendar())

        # Voix de GPT-Live (Duplex seulement, `docs/voice-profiles.md`) : la sélection `live_voice` (intégrée ou
        # originale), sinon la voix partagée ; reprise de la précédente si le fournisseur la refuse (PM-D4). Les autres
        # compositions (Realtime) ne lisent que `realtime_voice` : une voix `voice_…` ne leur parvient jamais.
        identities = None  # Duplex en mode assistant : l'identité de Maestro, lue chez Symphonia à chaque séance
        if isinstance(composition.selection.config, DuplexVoiceConfig):
            from jarvis.runtime.live_voice_runtime import LiveVoiceRuntime
            from jarvis.runtime.voice_profiles import resolve_live_voice
            if composition.assistant_mode:
                from jarvis.runtime.maestro_identity_client import MaestroIdentityClient
                identities = MaestroIdentityClient.for_core(core, journal=RuntimeJournal(settings.runtime_root))
            live_voices = LiveVoiceRuntime(resolve_live_voice({} if identities is not None else overrides, realtime_voice),
                                           runtime_root=settings.runtime_root,
                                           journal=RuntimeJournal(settings.runtime_root))
            if identities is None:
                live_voices.publish()

        async def realtime_factory(context: dict[str, object]):
            if live_voices is not None:
                identity = None
                if identities is not None:
                    identity = await identities.current()
                    live_voices.refresh(resolve_live_voice(identity.voice_settings(), realtime_voice,
                                                           fallback_voice=identity.fallback_voice))
                return await live_voices.open(lambda live_voice: LiveFrontendSession.connect(
                    api_key=api_key, voice=live_voice.voice_id, context=context,
                    architecture_config=composition.selection.config,
                    core=core,
                    prompt_overrides=prompt_overrides,
                    # Mode assistant : règles, consignes et note de jeu viennent de l'identité détenue par Symphonia.
                    assistant_mode=composition.assistant_mode,
                    identity=identity,
                    # Mode local : la description d'une voix originale devient la note d'interprétation (PM-D5).
                    voice_description=live_voice.description,
                ))
            session = await RealtimeFrontendSession.connect(
                api_key=api_key,
                model=openai_model,
                voice=realtime_voice,
                context=context,
                tools=surface_tools,
                continuous_brain=continuous_capture,
                conversational=direct_conversation,
                back_brain_delegation=composition.back_brain_delegation,
                architecture_config=composition.selection.config if direct_conversation else None,
                prompt_overrides=prompt_overrides,
                auto_turn=auto_turn,
                transcription_model=str(stack_values.get("transcription_model") or ""),
                transcription_language=str(stack_values.get("transcription_language") or ""),
                noise_reduction=str(stack_values.get("noise_reduction") or ""),
                vad_type=str(stack_values.get("vad_type") or ""),
                vad_eagerness=str(stack_values.get("vad_eagerness") or ""),
                vad_threshold=stack_values.get("vad_threshold"),
                vad_prefix_padding_ms=stack_values.get("vad_prefix_padding_ms"),
                vad_silence_duration_ms=stack_values.get("vad_silence_duration_ms"),
                reflex_max_output_tokens=reflex_output_cap,
                trace_text=trace_text,
            )
            if direct_conversation and isinstance(composition.selection.config, FrontBrainVoiceConfig):
                from jarvis.runtime.front_brain_factory import attach_front_brain
                attach_front_brain(session, composition.selection.config, context, overrides=overrides, journal=journal)
            return session

    journal = RuntimeJournal(settings.runtime_root)
    # Mot d'éveil de repos en SIMPLE : la touche manuelle, plus AU PLUS UN
    # détecteur vocal selon le bloc `wake_word` (`simple_wake_word` porte la
    # politique : Porcupine comme avant par défaut, openWakeWord si le Human
    # l'a activé, jamais les deux). Construits ici, rien n'est ouvert avant
    # `detections()` : sans réglage ni clé, aucun flux micro au repos.
    from jarvis.runtime import wake_word_settings
    from jarvis.adapters.wakeword_own_stream import OwnStreamWakeWordBackend
    from jarvis.runtime.simple_wake_word import simple_wake_backends

    # IDLE / SLEEP : propre à GPT-Live (Duplex). Les autres architectures gardent le repos unique.
    live_rest = composition.selection.config if isinstance(composition.selection.config, DuplexVoiceConfig) else None
    idle_speech = _idle_speech_detector(overrides, settings.runtime_root, journal) if live_rest is not None else None
    voice_wake_backends = simple_wake_backends(
        block=wake_word_settings.load(overrides),
        access_key=wake_key or "",
        keyword=os.getenv("JARVIS_WAKE_KEYWORD", "jarvis"),
        device=audio_input_device,
        fallback_sample_rate=stack.input_sample_rate,
        journal=journal,
        speech_detector=idle_speech,
    )
    wake = CompositeWakeWordBackend([KeyboardWakeWordBackend(key_name=manual_key), *voice_wake_backends])
    # Mode legacy : l'agent Claude est hébergé par le Control Center, et Voice
    # le joint lui-même par la boucle locale.
    #
    # Mode continu : Voice ne possède plus le modèle fort (Décision 19). Core
    # le joint à travers son `BrainBackend`, et ne pas construire la passerelle
    # ici est ce qui rend l'ancien chemin réellement inaccessible.
    if continuous_capture:
        claude = None
        journal.emit("claude.gateway", "Direct conversation has no execution gateway" if direct_conversation else "Mode continu : le modèle fort est joint par Core, pas par Voice",
                     data={"arch": composition.selection.config.architecture.value if direct_conversation else voice_arch.value})
    else:
        claude = ClaudeGateway(
            base_url=_control_center_url(),
            timeout_s=float(os.getenv("JARVIS_CLAUDE_TIMEOUT_S", "600")),
        )
        journal.emit("claude.gateway", "Passerelle vers l'agent Claude configurée", data={"url": claude.base_url})
    # Mode continu : le micro reste ouvert pendant que JARVIS parle. La capture
    # duplex retire son écho et ne laisse passer l'utilisateur que s'il parle
    # vraiment (docs/fixes/voice-duplex/). Pile OpenAI seulement : Gemini est
    # refusé en continu plus haut.
    echo_cancellation = bool(stack_values.get("echo_cancellation", True))
    capture_factory = None
    if continuous_capture:

        def capture_factory():
            from jarvis.adapters.webrtc_echo import create_echo_canceller
            from jarvis.audio.duplex import CaptureProcessor

            canceller = (
                create_echo_canceller(capture_rate=stack.input_sample_rate, render_rate=stack.output_sample_rate)
                if echo_cancellation
                else None
            )
            journal.emit(
                "voice.duplex",
                "Annulation d'écho active" if canceller is not None else "Garde d'écho seule (sans annulation d'écho)",
                level="info" if canceller is not None or not echo_cancellation else "warning",
                data={
                    "echo_cancellation": canceller is not None,
                    "requested": echo_cancellation,
                    "code": "duplex_aec" if canceller is not None else "duplex_guard_only",
                },
            )
            # Vérification du locuteur en ombre : elle observe la capture
            # nettoyée dans son propre fil et journalise, sans rien changer à
            # ce qui part vers le fournisseur. Sans moteur, rien n'est branché.
            verifier = _speaker_verifier(overrides, settings.runtime_root, journal)
            observer = None
            if verifier is not None:
                from jarvis.audio.speaker_shadow import SpeakerVerificationWorker

                observer = SpeakerVerificationWorker(
                    verifier,
                    sample_rate=stack.input_sample_rate,
                    diagnostics=journal,
                    # Solo Owner appliqué : les candidats écartés sont tracés
                    # comme entrée écartée (`voice.input.non_owner_dropped`).
                    enforce=authorization.owner_enforced,
                )
            # Solo Owner (tâche 06) : tampon de rejeu du début de phrase, en
            # mémoire seulement. La salle ouverte n'en a pas.
            return CaptureProcessor(
                capture_rate=stack.input_sample_rate,
                render_rate=stack.output_sample_rate,
                canceller=canceller,
                observer=observer,
                owner_buffer_ms=authorization.owner_buffer_ms if authorization.owner_enforced else None,
            )

    # Cerveau réflexe : la phrase courte qui fait patienter pendant que le
    # cerveau réfléchit. Le réglage du Control Center prime, la variable
    # d'environnement n'est que le défaut de secours (`jarvis/v2_config.py`) —
    # et le réglage jamais enregistré laisse la variable décider.
    stored_stack_values = voice_stack.stored_for(overrides, stack.id)
    try:
        ack_delay_s = (reflex_delay_s(stored_stack_values.get(REFLEX_DELAY_SETTING))
                       if reflex_enabled(stored_stack_values.get(REFLEX_ENABLED_SETTING)) else 0.0)
        reflex_require_work = reflex_requires_confirmed_work()
    except ConfigurationError as exc:
        # Un réglage illisible ne doit pas empêcher la voix de démarrer : on
        # retombe sur le comportement par défaut, et on le dit dans le journal.
        journal.emit("voice.reflex.setting_invalid", str(exc), level="warning",
                     data={"code": "reflex_setting_invalid"})
        ack_delay_s, reflex_require_work = DEFAULT_REFLEX_DELAY_MS / 1000.0, False
    # Plafond de jetons du réflexe (calibrage, `JARVIS_REFLEX_MAX_OUTPUT_TOKENS`) : lu une fois, avant
    # la première session (`realtime_factory`). Illisible : le défaut de l'adaptateur, dit au journal.
    try:
        reflex_output_cap = reflex_max_output_tokens()
    except ConfigurationError as exc:
        journal.emit("voice.reflex.setting_invalid", str(exc), level="warning",
                     data={"code": "reflex_setting_invalid", "setting": "JARVIS_REFLEX_MAX_OUTPUT_TOKENS"})
        reflex_output_cap = None
    # Diagnostic local : le texte généré dans `voice.assistant.generated`. Illisible : désactivé, et dit.
    try:
        trace_text = voice_trace_text_enabled()
    except ConfigurationError as exc:
        journal.emit("voice.trace_text.setting_invalid", str(exc), level="warning",
                     data={"code": "voice_trace_text_setting_invalid", "setting": "JARVIS_VOICE_TRACE_TEXT"})
        trace_text = False
    if trace_text:
        # Dit une fois, au démarrage : tant que ce réglage reste actif, le journal contient ce que la voix a dit.
        from jarvis.runtime.voice_generation_trace import GENERATED_KIND, TEXT_LIMIT
        journal.emit("voice.trace_text.enabled", "Texte généré par la voix journalisé (diagnostic local)",
                     level="warning", data={"setting": "JARVIS_VOICE_TRACE_TEXT", "limit_chars": TEXT_LIMIT,
                                            "kind": GENERATED_KIND})
    authorization, authorization_error = _conversation_authorization(overrides, journal)
    from jarvis.runtime.voice_metrics import VoiceSessionMetricRecorder
    metric_components = [{
        "role": "surface",
        "provider_id": stack.credential_provider,
        "model_id": effective_model or "(default)",
    }]
    if isinstance(composition.selection.config, FrontBrainVoiceConfig):
        metric_components.append({
            "role": "analysis",
            "provider_id": composition.selection.config.analysis_model.provider_id,
            "model_id": composition.selection.config.analysis_model.model_id,
        })
    from jarvis.runtime.agent_settings import resolve_agent_execution
    backend_execution = resolve_agent_execution(
        overrides, cwd=ROOT, runtime_root=settings.runtime_root,
    )
    metric_components.append({
        "role": "backend",
        "provider_id": backend_execution.provider,
        "model_id": backend_execution.model or "(provider-default)",
    })
    switch_handoff = switch_bus.handoff(composition.configuration_id)
    # Cache seulement (handoff board-session, Slice 03) : à chaque activation,
    # Voice prend la conversation de la Session Core ouverte
    # (`GET /v1/sessions/current`) ; ce point de départ ne sert que face à un
    # Core sans Sessions.
    initial_conversation_id = (
        switch_handoff.get("conversation_id") if isinstance(switch_handoff, dict)
        else switch_bus.conversation_id()
    )
    # Conversation Events de la voix (Mouth, réflexes, outils) vers Core
    # (handoff conversation-observability, Slice 03b) : relais borné, par lots,
    # jeton relu à chaque reconnexion. Core absent, rien ne bloque la parole.
    from jarvis.runtime.conversation_event_forwarder import CoreConversationEventTransport, ConversationEventForwarder

    conversation_events = ConversationEventForwarder(
        transport=CoreConversationEventTransport(host=settings.core_host, port=settings.core_port,
                                                 token_file=settings.token_file),
        journal=journal,
    )
    # PRESENTATION (Slice 11) : l'aiguillage d'éveil **est** la pile d'éveil que
    # le runtime reçoit. Sans séance vivante il rend exactement les détections
    # de `wake`, et aucun sous-système de PRESENTATION n'est construit — c'est
    # la frontière de non-régression de D14.
    from jarvis.runtime.presentation_runtime import (
        PresentationCoordinator,
        PresentationWakeRouter,
        presentation_architecture_refusal,
    )

    presentation_wake = PresentationWakeRouter(simple=wake, journal=journal)
    from jarvis.runtime.presentation_timeline import PresentationTimeline

    # Ligne de temps canonique de PRESENTATION (Slice 10, P6) : même relais que
    # la bouche, conversation de la voix **vivante** relue à chaque fait —
    # jamais figée ici, la conversation change avec la Session Core.
    presentation_timeline = PresentationTimeline(
        recorder=conversation_events,
        conversation_id=lambda: getattr(getattr(voice_holder.get("voice"), "runtime", None),
                                        "conversation_id", None),
        journal=journal,
    )
    # Le mode est relu **au moment de l'appel**, pas figé ici : le contrôleur
    # doit exister avant le runtime pour lui être passé, et c'est le runtime qui
    # possède l'observateur de mode. L'indirection est ce qui évite de poser un
    # attribut sur un objet déjà construit — et elle laisse un double de test
    # recevoir `presentation=` sans avoir à porter d'observateur.
    voice_holder: dict[str, object] = {}
    # **Composer PRESENTATION ne doit pas pouvoir empêcher Voice de démarrer.**
    # Cette branche est neuve, et elle tire un adaptateur de transcription, le
    # CLI d'agent et le transport de scène. Un `ImportError`, une clé illisible
    # ou un constructeur qui lève arrêteraient `python -m jarvis voice` — pour
    # un utilisateur de SIMPLE qui n'entrera jamais en PRESENTATION. `None`
    # rend exactement le comportement d'avant cette Slice : l'aiguillage sert
    # la pile d'éveil, aucun sous-système n'existe, et la ligne dit pourquoi.
    presentation = None
    try:
        composition_spec = _presentation_composition(
            settings=settings, overrides=overrides, journal=journal, stack=stack,
            api_key=api_key, wake_key=wake_key, manual_key=manual_key,
            audio_input_device=audio_input_device,
            behaving_mode=lambda: voice_holder["voice"].interaction_mode.mode,
            timeline=presentation_timeline, core=core,
        )
    except Exception as exc:  # noqa: BLE001 - dit, jamais avalé, et jamais bloquant
        journal.emit(
            "presentation.runtime.composition_failed",
            f"PRESENTATION n'a pas pu être composée : {type(exc).__name__}: {exc}. "
            "SIMPLE démarre normalement ; le mode PRESENTATION restera sans effet.",
            level="error",
            data={"code": "presentation_composition_failed",
                  "exception_type": type(exc).__name__},
        )
    else:
        presentation = PresentationCoordinator(
            router=presentation_wake,
            build=composition_spec.build,
            journal=journal,
            signals=signals,
            blockers=composition_spec.blockers,
            # Les objets montés qu'un arrêt brutal a laissés sont repris au
            # **démarrage**, pas seulement à la prochaine entrée en
            # PRESENTATION : sinon ils restent à l'écran aussi longtemps que
            # l'opérateur ne refait pas ce geste-là.
            reclaimer=composition_spec.reclaimer(),
            # Deux architectures ne portent pas PRESENTATION : legacy (aucun
            # `SpeechScheduler`, donc aucun tour adressé) et Duplex (GPT-Live
            # répond de lui-même à la salle, P11). Lu sur le runtime plutôt que
            # redérivé ici : une seule vérité, `presentation_architecture_refusal`.
            precondition=lambda: presentation_architecture_refusal(voice_holder["voice"]),
            timeline=presentation_timeline,
        )
    from jarvis.runtime.voice_evidence import VoiceEvidenceStore, evidence_enabled
    voice = PersistentVoiceRuntime(
        presentation=presentation,
        manual_wake_key=manual_key,
        core_token_file=settings.token_file,
        conversation_events=conversation_events,
        wakeword=presentation_wake,
        core=core,
        realtime_factory=realtime_factory,
        active_timeout_s=active_timeout,
        engagement_window_s=engagement_window_s,
        # Maestro : la veille se voit (orbe grise) dès qu'il faut redire son nom.
        visible_sleep=assistant_mode.is_symphonia,
        # Phrases fantômes : trace et WAV local de chaque tour vocal envoyé au cerveau, bornés, jamais transmis
        # (`JARVIS_VOICE_EVIDENCE=0` les coupe ; docs/voice-lifecycle.md § Phantom sentences).
        evidence_store=(VoiceEvidenceStore(settings.runtime_root / "voice-evidence", sample_rate=stack.input_sample_rate)
                        if evidence_enabled() else None),
        signals=signals,
        journal=journal,
        audio_input_device=audio_input_device,
        audio_output_device=audio_output_device,
        auto_turn=auto_turn,
        claude=claude,
        input_sample_rate=stack.input_sample_rate,
        output_sample_rate=stack.output_sample_rate,
        voice_arch=voice_arch,
        conversation_architecture=composition.selection.config.architecture if direct_conversation else None,
        conversation_model=effective_model or None,
        barge_in_decider=(composition.selection.config.barge_in_decider
                          if isinstance(composition.selection.config, DuplexVoiceConfig) else "provider"),
        configuration_id=composition.configuration_id,
        initial_conversation_id=initial_conversation_id if isinstance(initial_conversation_id, str) else None,
        switch_handoff=switch_handoff,
        switch_bus=switch_bus,
        metric_recorder_factory=lambda: VoiceSessionMetricRecorder(
            runtime_root=settings.runtime_root, journal=journal,
            architecture=operational_architecture,
            provider_id=stack.credential_provider, model_id=effective_model or "(default)",
            configuration_id=composition.configuration_id,
            pricing={"surface": overrides.get("live_pricing"),
                     "analysis": overrides.get("analysis_pricing"),
                     "backend": overrides.get("backend_pricing")},
            components=metric_components,
        ),
        capture_factory=capture_factory,
        reflex_delay_s=ack_delay_s if continuous_brain else 0.0,
        reflex_require_work=reflex_require_work,
        authorization=authorization,
        authorization_error=authorization_error,
        # Ce qui a été demandé, face à ce que la capture applique : publié au
        # Control Center (`.voice_capture`, tâche 08). Hors mode continu, sans objet.
        echo_cancellation=echo_cancellation if continuous_capture else None,
        # Retour utilisateur du 2026-10-29 : réveillé, JARVIS ne disait rien.
        greet_on_first_wake=os.getenv("JARVIS_VOICE_GREETING", "1").strip().lower() not in {"0", "false", "no", "off"},
        # IDLE puis SLEEP (docs/voice-lifecycle.md) : seulement GPT-Live ; la parole rouvre en IDLE si un
        # détecteur local la porte (pile de repos openWakeWord).
        sleep_timeout_s=live_rest.sleep_timeout_s if live_rest is not None else None,
        idle_speech_wake=idle_speech is not None and any(
            getattr(backend, "speech_detector", None) is idle_speech for backend in voice_wake_backends),
    )
    voice_holder["voice"] = voice
    if presentation is not None:
        await presentation.reclaim_orphans()
    if switch_handoff is not None:
        switch_bus.mark_handoff_loaded(switch_handoff)
    switch_coordinator = VoiceSwitchCoordinator(
        voice=voice, core=core, bus=switch_bus, configuration_id=composition.configuration_id,
        architecture=operational_architecture,
        model=effective_model or "(default)", journal=journal,
    )
    timeout_task = asyncio.create_task(
        _voice_timeout_loop(voice, signals, journal, switch_coordinator), name="jarvis-voice-timeout",
    )
    # Boutons « couper le micro » / « couper le son » de la fenêtre (Slice 16, `docs/voice-lifecycle.md`).
    from jarvis.runtime.voice_mute import voice_mute_loop
    mute_task = asyncio.create_task(voice_mute_loop(voice, signals, journal), name="jarvis-voice-mute")
    # Maestro s'ouvre actif (§ 9.5, Slice 03 maestro-hands-welcome-open-pages) : en mode assistant, une tâche unique
    # active la Voix une fois Symphonia prête, puis demande l'accueil du PA. Jamais la pile qui en remplace une autre.
    opening_task = None
    if assistant_mode.is_symphonia:
        if switch_handoff is None:
            from jarvis.runtime.assistant_opening import open_on_launch
            opening_task = asyncio.create_task(open_on_launch(voice, core, journal), name="jarvis-voice-launch-opening")
        else:
            journal.emit("voice.launch_opening.skipped", "Pile vocale remplacée : ni ouverture d'elle-même, ni accueil",
                         data={"reason": "voice_switch", "request_id": switch_handoff.get("request_id")})
    key = manual_key.upper()
    spoken = "Hey Jarvis" if any(isinstance(b, OwnStreamWakeWordBackend) for b in voice_wake_backends) else "Jarvis"
    wake_hint = f"Dites '{spoken}' ou appuyez sur {key}" if voice_wake_backends else f"Appuyez sur {key}"
    banner = f"Maestro Voice v0.2 en arrière-plan · {stack.label} · voix {realtime_voice}"
    journal.emit(
        "voice.stack",
        f"Pile vocale : {stack.label}",
        data={
            "stack": stack.id,
            "model": realtime_model or "(défaut)",
            "voice": realtime_voice,
            # Duplex : la voix GPT-Live réellement demandée (sélection Live ou voix partagée), `None` ailleurs.
            "live_voice": live_voices.current.to_payload() if live_voices is not None else None,
            "auto_turn": auto_turn,
            "arch": composition.selection.config.architecture.value if direct_conversation else voice_arch.value,
            # D'où vient `arch` : réglage du Control Center, variable
            # d'environnement, ou défaut calculé.
            "arch_source": "voice_architecture" if direct_conversation else arch_source,
            "compatibility": composition.selection.uses_compatibility_runtime,
            "configuration_id": composition.configuration_id,
            "conversation_model": realtime_model or None,
            "analysis_model": composition.selection.config.analysis_model.model_id if direct_conversation and isinstance(composition.selection.config, FrontBrainVoiceConfig) else None,
            # Ce qui a réellement été envoyé au fournisseur : en continu la
            # surface est bornée aux réflexes et son catalogue d'outils est vide
            # (Décision 34).
            "surface_reflex_only": continuous_brain,
            # Plafond de jetons du réflexe envoyé au fournisseur ; None = défaut de l'adaptateur.
            "reflex_max_output_tokens": reflex_output_cap,
            # Texte généré dans `voice.assistant.generated` (diagnostic local, désactivé par défaut).
            "voice_trace_text": trace_text,
            "input_sample_rate": stack.input_sample_rate,
            "output_sample_rate": stack.output_sample_rate,
        },
    )
    if auto_turn:
        print(f"{banner}. {wake_hint} pour parler; "
              f"Maestro répond dès que vous vous taisez. {key} de nouveau pour interrompre.")
    else:
        print(f"{banner}. {wake_hint} pour activer, puis à nouveau pour envoyer.")
    conversation_events.start()
    try:
        # Rend la main aussi à la demande d'arrêt du lanceur (« Quitter JARVIS ») ou quand l'utilisateur coupe la voix :
        # le `finally` ferme alors la séance et le micro (`voice.close()`), au lieu d'un `terminate` (Slice 05 v1-2).
        from jarvis.runtime.stop_request import stop_request_path
        released = await voice_lifecycle.run_until_released(voice.run(), stop_file=stop_request_path(),
                                                            runtime_root=settings.runtime_root)
        if released is not None:
            journal.emit("voice.lifecycle.released", "Voice s'arrête proprement",
                         data={"reason": released, "code": released})
    finally:
        timeout_task.cancel(); await asyncio.gather(timeout_task, return_exceptions=True)
        mute_task.cancel(); await asyncio.gather(mute_task, return_exceptions=True)
        if opening_task is not None:
            opening_task.cancel(); await asyncio.gather(opening_task, return_exceptions=True)
        try:
            await voice.close()
        finally:
            # Après la voix : ses dernières paroles périmées sont des fins de span.
            await conversation_events.aclose()
    return 0


async def _run_control_center_v2() -> int:
    from jarvis.runtime.control_center import ControlCenter
    from jarvis.runtime.journal import RuntimeJournal
    from jarvis.v2_config import V2Settings

    settings = V2Settings.load()
    runtime_root = settings.runtime_root
    journal = RuntimeJournal(runtime_root)
    ui_port = int(os.getenv("JARVIS_UI_PORT", str(DEFAULT_UI_PORT)))
    # Avant tout sous-processus : le brain Claude hérite du dossier de retours
    # de cette session (`JARVIS_FEEDBACK_DIR`).
    from jarvis.runtime.feedback_sessions import feedback_dir_label, feedback_session_dir
    try:
        feedback_dir = feedback_session_dir(ROOT)
        journal.emit("ui.feedback_session", "Dossier de retours utilisateur de la session", data={"path": feedback_dir_label(feedback_dir)})
    except OSError as exc:
        journal.emit("ui.feedback_session", f"Dossier de retours utilisateur non créé: {type(exc).__name__}", level="warning",
                     data={"code": "feedback_session_dir_failed"})

    # Le visage ai-visualizer est lance des qu'il est installe : sans lui, le
    # Control Center n'affiche qu'un fond noir. Son absence ne doit pas pour
    # autant empecher le Control Center de demarrer ; JARVIS_VISUALIZER_ENABLED
    # force l'un ou l'autre choix.
    visualizer: asyncio.subprocess.Process | None = None
    visualizer_url: str | None = None
    visualizer_root = ROOT / "third_party" / "ai-visualizer"
    visualizer_installed = (visualizer_root / "server.py").is_file()
    visualizer_flag = os.getenv("JARVIS_VISUALIZER_ENABLED", "").strip().lower()
    visualizer_forced = visualizer_flag in {"1", "true", "yes", "on"}
    if visualizer_forced and not visualizer_installed:
        raise RuntimeError("ai-visualizer is not installed; run `python scripts/bootstrap_third_party.py` first")
    visualizer_enabled = visualizer_forced if visualizer_flag else visualizer_installed
    if visualizer_enabled:
        visualizer_port = int(os.getenv("JARVIS_VISUALIZER_PORT", "8790"))
        config = {
            "name": "MAESTRO",
            "badge": "MVP",
            "face": "board",
            "port": visualizer_port,
            "bus_dir": str(runtime_root.resolve()),
            "thinking_sound": True,
        }
        (visualizer_root / "ai-visualizer.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        visualizer_env = os.environ.copy()
        visualizer_env.pop("OPENAI_API_KEY", None)
        visualizer_env.pop("PORCUPINE_ACCESS_KEY", None)
        visualizer = await asyncio.create_subprocess_exec(
            sys.executable,
            "server.py",
            "--no-open",
            cwd=str(visualizer_root),
            env=visualizer_env,
        )
        visualizer_url = f"http://127.0.0.1:{visualizer_port}/faces/board/"

    # Les sous-tâches de l'agent vivent ici, l'état de travail dans Core : un
    # relais borné les y porte (handoff work-state, tâche 11). Core absent,
    # rien ne bloque ; l'état attend puis est renvoyé en entier.
    from jarvis.runtime.work_ingress import CoreWorkTransport, WorkIngressForwarder

    work_ingress = WorkIngressForwarder(
        source="claude",
        transport=CoreWorkTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    # Le panneau Agents lit l'état normalisé dans Core (tâche 13), par sa
    # propre connexion : lecture seule, jamais celle du relais.
    from jarvis.runtime.work_view import CoreWorkView
    from jarvis.runtime.live_status import CoreLiveStatusView

    work_view = CoreWorkView(
        CoreWorkTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    live_view = CoreLiveStatusView(
        CoreWorkTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    # Conversation Events des sous-agents Claude (Slice 03b), par le même
    # socle que le relais d'état de travail, sur sa propre connexion.
    from jarvis.runtime.conversation_event_forwarder import CoreConversationEventTransport, ConversationEventForwarder

    conversation_events = ConversationEventForwarder(
        transport=CoreConversationEventTransport(host=settings.core_host, port=settings.core_port,
                                                 token_file=settings.token_file),
        journal=journal,
    )
    # Lecture des Conversation Events pour la timeline (Slice 04) : le
    # navigateur passe par le Control Center, qui lit Core sur sa propre connexion.
    from jarvis.runtime.conversation_event_view import ConversationEventView, CoreConversationEventReader

    conversation_event_view = ConversationEventView(
        CoreConversationEventReader(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    # Scène constellation (Slice 03) : relais sans état, par sa propre
    # connexion ; les long-polls n'occupent pas celle du panneau Agents.
    from jarvis.runtime.scene_view import CoreSceneTransport, CoreSceneView

    scene_view = CoreSceneView(
        CoreSceneTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    # Mode d'interaction : Core possède la valeur effective, dérivée du type du
    # Board actif ; ce Control Center la lit pour l'afficher (Slice 01b). Sa
    # propre connexion, pour qu'un jeton périmé ici ne ferme pas celle du panneau Agents.
    from jarvis.runtime.interaction_mode_view import CoreInteractionModeTransport, CoreInteractionModeView

    interaction_mode_view = CoreInteractionModeView(
        CoreInteractionModeTransport(host=settings.core_host, port=settings.core_port,
                                     token_file=settings.token_file),
        journal=journal,
    )
    # Outils d'affichage du cerveau (Slice 06) : déclarés au CLI seulement si
    # `scene.enabled` ; le serveur MCP joint Core avec ces coordonnées.
    from jarvis.runtime.display_mcp import DisplayMcpTarget
    # Outils Bare Hands du cerveau (Slice 12) : déclarés au CLI seulement si
    # l'utilisateur a allumé Bare Hands. Ce serveur MCP joint **ce** Control
    # Center, pas Core : Bare Hands n'existe nulle part dans Core.
    from jarvis.runtime.barehands_mcp import BarehandsMcpTarget
    from jarvis.runtime.drive_mcp import DriveMcpTarget
    from jarvis.runtime.presentation_studio_mcp_support import PresentationMcpTarget
    # Réglages : même Control Center, mais déclaré au cerveau en toutes
    # circonstances (voir `settings_mcp`).
    from jarvis.runtime.settings_mcp import ConsoleMcpTarget
    # Passerelle `jarvis-tools` (plugins MCP, Slice 05) : mêmes coordonnées de
    # Core que l'affichage ; remise aux deux CLI, sans interrupteur.
    from jarvis.runtime.tools_gateway_mcp import ToolsGatewayTarget

    # Sessions et Boards de Core (handoff board-session, Slice 04a) : le pool
    # des cerveaux de Board adopte la liaison foreground, ouvre une Session sur
    # `restart {new_conversation}` et rapporte le CLI réel. Sa propre connexion.
    from jarvis.runtime.core_sessions import CoreSessionTransport

    # Contexte global du cerveau (docs/context-global.md) : sous la racine de
    # données du PC, jamais dans le dépôt, puisque l'agent y écrit librement.
    from jarvis.adapters.global_context import global_context_root
    # Mémoire des Boards (board-memory-workspace-inspector, Slice 03) : même racine.
    from jarvis.domain.board_memory import BOARDS_DIR

    # Déclarations des sous-agents (hook `PreToolUse`, registre local) vers l'historique des missions de Core
    # (organic-agent-orchestration, Slice 05), et sa lecture seule pour `/api/missions*`. Chacun sa connexion.
    from jarvis.runtime.declaration_relay import CoreMissionTransport, DeclarationRelay
    from jarvis.runtime.mission_view import CoreMissionView

    declaration_relay = DeclarationRelay(
        runtime_root=runtime_root,
        source="claude",
        transport=CoreMissionTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    mission_view = CoreMissionView(
        CoreMissionTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    # Runtime des relations (Slice 06) : outils de relation des agents -> Core, sa propre connexion.
    from jarvis.runtime.relation_relay import RelationRelay

    relation_relay = RelationRelay(
        declarations=declaration_relay,
        transport=CoreMissionTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        runtime_root=runtime_root,
        journal=journal,
    )

    # Mode assistant Symphonia (`docs/symphonia-assistant-mode.md` §§ 3 et 8) : résolu une fois ici, par le résolveur
    # unique. Le bloc `assistant` de `/api/status` est relu de Core `/v1/health`, sa propre connexion, jamais recalculé.
    from jarvis.runtime.assistant_containment import process_assistant_mode
    from jarvis.runtime.assistant_status import AssistantStatusView
    from jarvis.runtime.core_forwarder import CoreLoopbackTransport

    assistant_mode = process_assistant_mode()
    assistant_status = AssistantStatusView(
        assistant_mode,
        CoreLoopbackTransport(host=settings.core_host, port=settings.core_port, token_file=settings.token_file),
        journal=journal,
    )
    journal.emit("ui.assistant_mode", "Mode assistant Symphonia : agent local fermé, choix du cerveau verrouillé"
                 if assistant_mode.is_symphonia else "Mode local : cerveau de Jarvis",
                 data={"mode": assistant_mode.mode.value, "source": assistant_mode.source,
                       "symphonia_origin": assistant_mode.symphonia_origin})

    control = ControlCenter(
        assistant=assistant_mode,
        assistant_status=assistant_status,
        global_context_dir=global_context_root(settings.data_root),
        boards_dir=Path(settings.data_root).expanduser().resolve() / BOARDS_DIR,
        sessions=CoreSessionTransport(host=settings.core_host, port=settings.core_port,
                                      token_file=settings.token_file),
        runtime_root=runtime_root,
        project_root=ROOT,
        visualizer_url=visualizer_url,
        work_ingress=work_ingress,
        conversation_events=conversation_events,
        declaration_relay=declaration_relay,
        mission_view=mission_view,
        relation_relay=relation_relay,
        conversation_event_view=conversation_event_view,
        work_view=work_view,
        live_view=live_view,
        scene_view=scene_view,
        interaction_mode_view=interaction_mode_view,
        display_mcp=DisplayMcpTarget(
            core_host=settings.core_host, core_port=settings.core_port,
            token_file=settings.token_file, runtime_root=runtime_root,
        ),
        # `jarvis-barehands` est le MCP du cerveau LOCAL (Claude du Control Center). Édition `presentation` : jamais
        # déclaré (ni `barehands-mcp.json`), et ce n'est plus une affaire d'assets — le paquet livre MediaPipe
        # (décision D5, docs/windows-packaging.md › Bare Hands assets), seul l'instantané amont Barehands (AGPL) reste
        # exclu. En mode local, Bare Hands y reste une surface de développement (le cerveau confiné de l'édition ne
        # reçoit que les serveurs déclarés ici, docs/product-capabilities.md). En mode assistant le cerveau est le PA :
        # il allume ou endort Bare Hands par la capacité locale `barehands` (contrat C3,
        # docs/symphonia-assistant-mode.md § 10), la personne par la roue (docs/barehands-contracts.md § 1) — ce MCP
        # n'y aurait pas de lecteur (aucun cerveau local ne répond, § 3).
        barehands_mcp=None if _process_edition_value() == "presentation"
        else BarehandsMcpTarget("127.0.0.1", ui_port, runtime_root),
        console_mcp=ConsoleMcpTarget("127.0.0.1", ui_port, runtime_root),
        # `jarvis-workspace` (board-memory-workspace-inspector, Slice 06) : même Control Center.
        workspace_mcp=ConsoleMcpTarget("127.0.0.1", ui_port, runtime_root),
        # `jarvis-memory` (memory-intelligence-knowledge, Slice 05b) : même Control Center.
        memory_mcp=ConsoleMcpTarget("127.0.0.1", ui_port, runtime_root),
        # `jarvis-capture` (Slice 09) : même Control Center, même forme de cible.
        capture_mcp=ConsoleMcpTarget("127.0.0.1", ui_port, runtime_root),
        # `jarvis-presentation` (interactive-presentation-studio, Slice 21) : Core pour les routes du Studio, ce Control Center
        # pour l'explorateur et le plein écran ; déclaré avec l'affichage.
        presentation_mcp=PresentationMcpTarget(
            DisplayMcpTarget(core_host=settings.core_host, core_port=settings.core_port,
                             token_file=settings.token_file, runtime_root=runtime_root),
            ConsoleMcpTarget("127.0.0.1", ui_port, runtime_root)),
        # `jarvis-drive` en lecture seule (2026-10-07) : Core sait chercher et lire, le cerveau doit pouvoir aussi.
        # Édition écrite dans l'environnement du serveur (Slice 05 presentation-edition) : cadrage de `drive_read`.
        drive_mcp=DriveMcpTarget(runtime_root=runtime_root, read_only=True,
                                 edition=_process_edition_value()),
        tools_mcp=ToolsGatewayTarget(
            core_host=settings.core_host, core_port=settings.core_port,
            token_file=settings.token_file, runtime_root=runtime_root,
            edition=_process_edition_value(),
        ),
    )
    await control.start(port=ui_port)
    url = f"http://127.0.0.1:{ui_port}/"
    print(f"Maestro Control Center ready on {url}")
    if visualizer is not None:
        journal.emit("ui.visualizer", "ai-visualizer launched", data={"url": visualizer_url, "pid": visualizer.pid})
    else:
        reason = "desactive par JARVIS_VISUALIZER_ENABLED" if visualizer_flag else "non installe"
        journal.emit("ui.visualizer", f"ai-visualizer {reason} ; pas de visage", data={"enabled": False, "installed": visualizer_installed})
    try:
        await asyncio.sleep(0.5)
        if _open_browser_enabled():
            webbrowser.open(url)
        else:
            journal.emit("ui.browser", "onglet non ouvert (JARVIS_OPEN_BROWSER=0)", data={"url": url, "opened": False})
        # Lancé par le lanceur du produit : « Quitter JARVIS » demande l'arrêt par fichier (docs/product-install.md ›
        # Launcher) ; le `finally` ci-dessous arrête alors le Control Center proprement. Sinon : attente sans fin.
        from jarvis.runtime.stop_request import stop_request_path, wait_for_stop_request
        stop_file = stop_request_path()
        stop = asyncio.create_task(wait_for_stop_request(stop_file) if stop_file is not None else asyncio.Event().wait(),
                                   name="jarvis-control-center-wait")
        watched = {stop}
        waiter = None
        if visualizer is not None:
            waiter = asyncio.create_task(visualizer.wait(), name="jarvis-visualizer-wait")
            watched.add(waiter)
        done, pending = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if stop in done and stop_file is not None:
            journal.emit("ui.stop_requested", "Arrêt propre demandé par le lanceur")
        if waiter is not None and waiter in done and visualizer.returncode not in (None, 0):
            raise RuntimeError(f"ai-visualizer exited with code {visualizer.returncode}")
        return 0
    finally:
        await control.stop()
        if visualizer is not None and visualizer.returncode is None:
            visualizer.terminate()
            try:
                await asyncio.wait_for(visualizer.wait(), timeout=3)
            except asyncio.TimeoutError:
                visualizer.kill(); await visualizer.wait()


async def _voice_timeout_loop(voice, signals, journal=None, switch_coordinator=None) -> None:
    """Publish the liveness heartbeat. A transient bus or timeout failure must
    never end this loop: the Control Center reads a missing heartbeat as
    "voice OFFLINE" and blanks the face while Voice is in fact still running."""
    reported = False
    handled_stop_request: str | None = None
    channel = VoiceChannelReporting()
    while True:
        await asyncio.sleep(1.0)
        try:
            signals.heartbeat()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not reported and journal is not None:
                journal.emit(
                    "voice.heartbeat_degraded",
                    f"Heartbeat publication failed, continuing: {type(exc).__name__}: {exc}",
                    level="warning",
                )
                reported = True
        else:
            reported = False
        runtime_reporter = getattr(voice, "voice_runtime_report", None)
        runtime_publisher = getattr(signals, "voice_runtime", None)
        if callable(runtime_reporter) and callable(runtime_publisher):
            try:
                runtime_publisher(runtime_reporter())
            except Exception:
                pass
        try:
            handled_stop_request = await _handle_live_ui_supervision(
                voice, signals, journal, handled_stop_request,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if journal is not None:
                journal.emit(
                    "voice.live_supervision_degraded",
                    f"Live UI supervision failed: {type(exc).__name__}", level="warning",
                    data={"code": "live_ui_supervision_degraded"},
                )
        try:
            await _report_voice_channel(voice, journal, channel)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: once per episode, the loop keeps supervising
            if not channel.degraded and journal is not None:
                journal.emit("voice.channel.supervision_degraded",
                             f"Voice channel supervision failed: {type(exc).__name__}", level="warning",
                             data={"code": "voice_channel_supervision_degraded",
                                   "exception_type": type(exc).__name__})
            channel.degraded = True
        else:
            channel.degraded = False
        if switch_coordinator is not None:
            try:
                await switch_coordinator.poll()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if journal is not None:
                    journal.emit(
                        "voice.switch.failed", "Voice switch coordination failed", level="error",
                        data={"code": "voice_switch_failed", "exception_type": type(exc).__name__},
                    )
        # Safety supervision is independent from the best-effort visual bus.
        # A locked heartbeat file must not keep a billable session alive.
        try:
            await voice.check_timeout()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if journal is not None:
                journal.emit(
                    "voice.timeout_check_failed",
                    f"Voice idle supervision failed: {type(exc).__name__}",
                    level="warning",
                )


async def _handle_live_ui_supervision(voice, signals, journal, handled_request_id: str | None):
    """Publish Duplex details and consume at most one idempotent Stop request."""
    reporter = getattr(voice, "live_runtime_report", None)
    publish_live = getattr(signals, "live_runtime", None)
    read_stop = getattr(signals, "read_live_stop_request", None)
    complete_stop = getattr(signals, "complete_live_stop", None)
    if not all(callable(value) for value in (reporter, publish_live, read_stop, complete_stop)):
        return handled_request_id
    report = reporter()
    publish_live(report)
    request = read_stop()
    request_id = request.get("request_id") if isinstance(request, dict) else None
    if not isinstance(request_id, str) or request_id == handled_request_id:
        return handled_request_id
    from jarvis.domain.voice_frontend import VoiceStopReason
    # Une session qui n'est pas celle de ce processus Voice est typiquement une
    # orpheline d'avant redémarrage : Voice n'a rien à couper, seul le reaper de
    # Core peut la conclure. Répondre « réessayez » enverrait dans une boucle qui
    # ne peut pas aboutir, alors l'interface n'offre plus le bouton (`manual`).
    if not isinstance(report, dict) or request.get("session_id") != report.get("session_id"):
        complete_stop(request, status="failed",
                      message="Session Live hors de ce processus Voice : Core la referme lui-même.")
        if journal is not None:
            journal.emit("voice.live_stop_not_owned",
                         "Control Center Live stop targeted another session", level="warning",
                         data={"code": "live_stop_not_owned"})
        return request_id
    try:
        await voice.mute(VoiceStopReason.USER)
    except Exception as exc:
        complete_stop(request, status="failed",
                      message=f"Arrêt Live non confirmé ({type(exc).__name__}). Réessayez.")
        if journal is not None:
            journal.emit("voice.live_stop_failed", "Control Center Live stop failed", level="error",
                         data={"code": "live_stop_failed", "exception_type": type(exc).__name__})
    else:
        complete_stop(request, status="accepted")
        if journal is not None:
            journal.emit("voice.live_stop_accepted", "Control Center Live stop accepted",
                         data={"request_id": request_id})
    return request_id


@dataclass(slots=True)
class VoiceChannelReporting:
    """Ce que la boucle de Voice retient d'un tic à l'autre pour le canal vocal (unified-chat Slice 04)."""

    #: Dernière demande « Passer au chat » exécutée : idempotence par `request_id`.
    handled_request_id: str | None = None
    #: Acquittement pas encore reçu par Core : rejoint à chaque rapport jusqu'à ce qu'il passe.
    pending_ack: dict[str, object] | None = None
    #: Panne de supervision en cours (journalisée une fois par épisode).
    degraded: bool = False
    #: Dernière demande de réveil (réouverture de Maestro, Slice 03 mhw) déjà confiée à la boucle de Voice.
    handled_wake_id: str | None = None


async def _report_voice_channel(voice, journal, channel: VoiceChannelReporting) -> None:
    """Rapporter l'état du canal à Core ; exécuter au plus une fois la demande « Passer au chat » rendue en réponse.

    Même mécanique que `_handle_live_ui_supervision` (Live stop), la demande
    venant de Core au lieu d'un fichier : `voice.mute(VoiceStopReason.USER)`,
    puis un rapport d'acquittement immédiat. Ne touche ni Core, ni Brain, ni
    Session, ni Board, ni `InteractionMode`. Une panne de rapport est dite par
    `send_voice_channel_report`, une fois par épisode ; rien ne lève ici.
    """

    send = getattr(voice, "send_voice_channel_report", None)
    if not callable(send):
        return
    answer = await send(ack=channel.pending_ack)
    if answer is None:
        return
    if answer.get("accepted", True) is True:
        channel.pending_ack = None
    _honour_voice_wake(voice, journal, channel, answer.get("wake_request"))
    request = answer.get("disable_request")
    request_id = request.get("request_id") if isinstance(request, dict) else None
    if not isinstance(request_id, str) or request_id == channel.handled_request_id:
        return
    if _voice_state(voice) == "connecting":
        # `activate()` attend encore le fournisseur : un `mute()` maintenant ne
        # trouverait aucune session à fermer et l'activation passerait ACTIVE
        # juste après. La demande reste non traitée ; le tic suivant la reprend
        # (ACTIVE -> mute, retour seul au fond ou en erreur -> acquittement),
        # sinon Core la fait expirer et le Chat reste verrouillé.
        return
    channel.handled_request_id = request_id
    channel.pending_ack = await _honour_voice_disable(voice, journal, request_id)
    answer = await send(ack=channel.pending_ack)
    if answer is not None and answer.get("accepted", True) is True:
        channel.pending_ack = None


def _voice_state(voice) -> str | None:
    return getattr(getattr(getattr(voice, "runtime", None), "state", None), "value", None)


def _honour_voice_wake(voice, journal, channel: VoiceChannelReporting, request: object) -> None:
    """Réveil à la réouverture de Maestro (Slice 03 maestro-hands-welcome-open-pages, client § 9.5), une fois par demande.

    Confié à la boucle de Voice (`request_open("reopen")`) sans l'attendre : ce tic de supervision ne reste pas bloqué
    pendant que le fournisseur répond. Core conclut la demande en voyant `connecting` / `active` dans un rapport, sinon
    elle expire et le dit. Aucun accueil : la séance s'ouvre en silence. Ne lève pas.
    """

    request_id = request.get("request_id") if isinstance(request, dict) else None
    if not isinstance(request_id, str) or request_id == channel.handled_wake_id:
        return
    channel.handled_wake_id = request_id
    state = _voice_state(voice)
    opener = getattr(voice, "request_open", None)
    if state != "background" or not callable(opener):
        if journal is not None:
            journal.emit("voice.channel.wake_ignored", "Réouverture de Maestro : la voix n'est pas au repos",
                         data={"request_id": request_id, "voice_state": state})
        return
    opener("reopen")
    if journal is not None:
        journal.emit("voice.channel.wake_requested", "Réouverture de Maestro : la voix se réveille",
                     data={"request_id": request_id})


async def _honour_voice_disable(voice, journal, request_id: str) -> dict[str, object]:
    """Couper la session vocale pour le Chat ; l'acquittement `accepted` ou `failed` à rendre à Core."""

    from jarvis.domain.voice_channel import VOICE_DISABLE_FAILED
    from jarvis.domain.voice_frontend import VoiceStopReason

    def state() -> str | None:
        return _voice_state(voice)

    if state() != "background":  # déjà au fond (délai, touche) : rien à couper, le but est atteint
        try:
            await voice.mute(VoiceStopReason.USER)
        except Exception as exc:  # noqa: BLE001 - capture: acknowledged `failed` to Core and journaled
            if journal is not None:
                journal.emit("voice.channel.disable_failed", "Chat switch: voice mute failed", level="error",
                             data={"request_id": request_id, "code": VOICE_DISABLE_FAILED,
                                   "exception_type": type(exc).__name__})
            return {"request_id": request_id, "result": "failed", "code": VOICE_DISABLE_FAILED}
    if state() != "background":
        if journal is not None:
            journal.emit("voice.channel.disable_failed", "Chat switch: voice did not return to background",
                         level="error", data={"request_id": request_id, "code": VOICE_DISABLE_FAILED,
                                              "voice_state": state()})
        return {"request_id": request_id, "result": "failed", "code": VOICE_DISABLE_FAILED}
    if journal is not None:
        journal.emit("voice.channel.disable_accepted", "Chat switch: voice returned to background",
                     data={"request_id": request_id})
    return {"request_id": request_id, "result": "accepted", "code": None}


# Les rôles longue durée sont ceux qui peuvent mourir sans témoin ; les
# commandes ponctuelles rapportent déjà leur erreur au terminal.
_SUPERVISED_ROLES = {"core": "core", "voice": "voice", "control-center": "ui", "run": "run"}


def _arm_crash_capture(command: str) -> None:
    """Armer faulthandler et les hooks d'exception pour ce rôle.

    Sans cela un crash natif (0xC0000005 dans PortAudio ou Porcupine) tue le
    processus sans qu'aucun `except` ne s'exécute et sans qu'aucune trace
    n'atteigne le journal.
    """
    role = _SUPERVISED_ROLES.get(command)
    if role is None:
        return
    try:
        from jarvis.v2_config import V2Settings

        install_crash_guard(runtime_root=V2Settings.load().runtime_root, role=role)
        install_asyncio_crash_guard(asyncio.get_running_loop())
    except Exception as exc:
        # Le diagnostic ne doit jamais empêcher Jarvis de démarrer.
        print(f"Jarvis: capture de crash indisponible ({exc})", file=sys.stderr)


async def _amain(argv: list[str] | None = None) -> int:
    parser = _parser()
    args, unknown = parser.parse_known_args(argv)
    if unknown and args.command != "routing-hook":
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    # `routing-hook` tolère un argument inconnu (reprise QA M1) : un lanceur plus récent ne doit jamais faire sortir
    # le hook en 2, ce qui ferait refuser l'appel `Agent` par le CLI.
    if args.command == "launch":
        # Lanceur du produit installé (Slice 07, `docs/product-install.md`) : AVANT tout chargement d'environnement,
        # pour qu'un refus (marqueur, `LOCALAPPDATA`) soit montré et écrit par le lanceur lui-même, jamais perdu
        # dans une console absente (`pythonw.exe`). Chaque enfant charge son environnement lui-même.
        from jarvis.runtime.product_launcher import main as launch_main

        # Appel direct (bloquant) : rien d'autre ne tourne sur cette boucle, et Ctrl+C arrive au lanceur, qui arrête ses enfants.
        # Le mode (`--mode`, `--symphonia-url`) est résolu PAR le lanceur : un refus y sort en 2 avec sa ligne
        # `jarvis-launch: <code>: <message>` (contrat Desktop, `docs/symphonia-assistant-mode.md` § 9).
        return launch_main(cli_mode=args.mode, cli_url=args.symphonia_url, state_file=args.state_file)
    load_project_environment()
    command = args.command or "health"
    _apply_cli_assistant_mode(args)
    _arm_crash_capture(command)
    if command == "core": return await _run_core_v2()
    if command == "voice": return await _run_voice_v2()
    if command == "control-center": return await _run_control_center_v2()
    if command == "wake-word":
        from jarvis.runtime.wake_word_install import run_cli as wake_word_cli

        return wake_word_cli(args)
    if command == "drive-auth": return await _drive_auth()
    if command == "drive-mcp": return await _drive_mcp()
    if command == "support-bundle":
        from jarvis.runtime.support_bundle import run_cli as support_bundle_cli

        return support_bundle_cli(args)
    if command == "secrets-restore":
        from jarvis.runtime.local_secrets import restore_backup

        written = restore_backup(Path(args.backup), Path(args.out))
        print(f"Contenu d'origine écrit dans {written} (clés en clair : supprimez ce fichier après usage).")
        return 0
    if command == "display-mcp": return await _display_mcp()
    if command == "barehands-mcp": return await _barehands_mcp()
    if command == "console-mcp": return await _console_mcp()
    if command == "tools-mcp": return await _tools_mcp()
    if command == "memory-mcp": return await _memory_mcp()
    if command == "workspace-mcp": return await _workspace_mcp()
    if command == "capture-mcp": return await _capture_mcp()
    if command == "presentation-mcp": return await _presentation_mcp()
    if command == "remotion-mcp": return await _remotion_mcp()
    if command == "barehands-replay": return _barehands_replay(args)
    if command == "routing-hook":
        try:
            from jarvis.runtime.routing_hook import main as routing_hook_main
        except Exception as exc:  # noqa: BLE001 - argued: a broken hook import refuses relation tools, says it, exits 0
            from jarvis.runtime import hook_failsafe

            return hook_failsafe.main(runtime_root=args.runtime_root or None,
                                      cause=f"{type(exc).__name__}: {exc}"[:200])

        return routing_hook_main([*(["--runtime-root", args.runtime_root] if args.runtime_root else []),
                                  *(["--spawn-guard"] if args.spawn_guard else [])])
    if command == "owner-voice":
        from jarvis.runtime.owner_voice import run_cli
        return run_cli(args)
    config = AppConfig.load(args.config)
    if command == "run": return await _run_voice(config, no_preflight=args.no_preflight)
    if command == "text": return await _run_text(config, message=args.message)
    if command == "health": return await _health(config, skip_audio=getattr(args, "skip_audio", False))
    if command == "reindex": return await _reindex(config)
    raise AssertionError(command)


def main() -> None:
    try:
        raise SystemExit(asyncio.run(_amain()))
    except SystemExit:
        raise
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (JarvisError, RuntimeError) as exc:
        report_fatal(exc, context={"source": "cli"})
        print(f"Jarvis: {exc}", file=sys.stderr); raise SystemExit(2) from None
    except BaseException as exc:
        # Une exception non prévue partait jusqu'ici dans la console sans jamais
        # rejoindre le journal : le Control Center n'en voyait rien.
        report_fatal(exc, context={"source": "cli"})
        raise


if __name__ == "__main__":
    main()
