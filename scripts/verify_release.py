#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> None:
    print(f"FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def _package_of(path: Path, level: int) -> str:
    """Paquet de base d'un import relatif : `from . import x` dans `jarvis/runtime/` → `jarvis.runtime`."""

    if not level:
        return ""
    folders = path.resolve().relative_to(ROOT).parts[:-1]
    return ".".join(folders[: len(folders) - (level - 1)])


#: Tests that must exist for the release gate of the Presentation Studio (Slice 11 carry-forward, item 3): the crash drills of the authoring
#: planner and the privacy assertions that no draft text reaches a log. The sweep runs them; here they must at least be present and non-empty.
STUDIO_REQUIRED_TESTS = {
    "tests/unit/test_presentation_studio_authoring_crash.py": 5,
    "tests/unit/test_presentation_studio_authoring_service.py": "test_untrusted_text_is_stored_as_text_and_never_reaches_the_logs",
    "tests/unit/test_presentation_studio_authoring_routes.py": 1,
    "tests/unit/test_presentation_studio_release_faults.py": "test_no_draft_title_note_or_label_text_reaches_a_log_a_trace_or_the_event_store",
}


def presentation_studio_findings(root: Path = ROOT) -> list[str]:
    """Findings (an empty list is a pass) of the release verifier items of the Presentation Studio that need no model.

    The authoring planner prompt must be registered, read only, not editable, and attached to exactly the conversation programs that declare
    the presentation tools; its content fingerprint must be the one every committed piece of evidence was gathered with; the crash drills
    and the privacy assertions of the authoring must exist. Importing the package is the only side effect.
    """

    sys.path.insert(0, str(root))
    try:
        from jarvis.domain.presentation_studio_authoring_policy import PLANNER_PROMPT, PROMPT_FINGERPRINT, PROMPT_ID
        from jarvis.runtime.prompt_catalog import default_prompt_registry
    finally:
        sys.path.pop(0)
    found: list[str] = []
    registry = default_prompt_registry()
    try:
        descriptor = registry.require(PROMPT_ID)
    except Exception as exc:  # noqa: BLE001 - a missing prompt is the finding, whatever the registry raises
        return [f"planner prompt {PROMPT_ID} is not registered: {exc}"]
    if descriptor.default_text != PLANNER_PROMPT:
        found.append("registered planner text differs from PLANNER_PROMPT")
    if descriptor.apply_policy != "read_only" or descriptor.editable:
        found.append("planner prompt is editable or not read_only")
    declaring = {p.program_id for p in registry.programs
                 if any(step.prompt_id == "backend.claude.conversation.presentation" for step in p.steps)}
    attached = {p.program_id for p in registry.programs if any(step.prompt_id == PROMPT_ID for step in p.steps)}
    if not declaring or attached != declaring:
        found.append(f"planner attached to {sorted(attached)} but the presentation tools are declared by {sorted(declaring)}")
    # Remotion Slice 15: the planner now writes Remotion scenes, so the evidence that counts is the one gathered with THIS planner, in the
    # Remotion handoff. The HTML planner's evidence of `jarvis-interactive-presentation-studio` (Slices 11 and 22) stays as history.
    evidence = root / "tasks" / "jarvis-remotion-presentation-integration" / "slices" / "15-remotion-one-shot-authoring" / "evidence"
    recorded: dict[str, str] = {}
    rig = evidence / "fake-author-rig.json"
    if rig.is_file():
        recorded["scripted rig (Slice 15)"] = json.loads(rig.read_text(encoding="utf-8"))["prompt"]["fingerprint"]
    for path in sorted(evidence.glob("authoring-real-traces*.json")):
        recorded[path.name] = json.loads(path.read_text(encoding="utf-8")).get("planner_fingerprint", "")
    if "scripted rig (Slice 15)" not in recorded:
        found.append("the Slice 15 rig evidence is missing")
    if not any(name.startswith("authoring-real-traces") for name in recorded):
        found.append("the Slice 15 real-model authoring traces are missing (release gate: re-run for Remotion scenes)")
    for name, fingerprint in recorded.items():
        if fingerprint != PROMPT_FINGERPRINT:
            found.append(f"evidence {name} was gathered with planner fingerprint {fingerprint[:12]!r}, the code has {PROMPT_FINGERPRINT[:12]!r}")
    for relative, needed in STUDIO_REQUIRED_TESTS.items():
        path = root / relative
        if not path.is_file():
            found.append(f"missing release test file {relative}")
            continue
        text = path.read_text(encoding="utf-8")
        count = text.count("\ndef test_") + text.count("\nasync def test_")
        if isinstance(needed, int) and count < needed:
            found.append(f"{relative} has {count} tests, expected at least {needed}")
        if isinstance(needed, str) and needed not in text:
            found.append(f"{relative} lost {needed}")
    return found


#: Remotion handoff (jarvis-remotion-presentation-integration, Slice 22): the release tests that must exist, by file and by name. A renamed or
#: deleted release test is a finding, so the gate cannot pass vacuously.
REMOTION_REQUIRED_TESTS = {
    "tests/unit/test_remotion_release_flows.py": ("test_the_remotion_journey_from_a_brief_to_exports_import_promotion_and_a_newer_version_trial",),
    "tests/unit/test_remotion_release_faults.py": (
        "test_without_the_runtime_every_door_is_a_typed_refusal_and_nothing_plays_or_falls_back",
        "test_after_a_restart_without_the_runtime_a_remotion_document_is_still_remotion_and_still_refused",
        "test_the_fault_matrix_covers_every_fault_of_the_release_brief"),
    "tests/unit/test_remotion_no_fallback_privacy.py": (
        "test_the_files_that_name_the_slidecar_engine_are_the_reviewed_list",
        "test_no_error_handler_and_no_default_branch_of_the_engine_policy_ever_yields_slidecar",
        "test_no_tool_of_any_declared_mcp_server_exposes_an_engine_an_actor_or_a_fallback",
        "test_the_player_sandbox_evidence_shows_zero_hits_on_the_http_tcp_udp_dns_and_webrtc_sinks_with_negative_controls",
        "test_no_committed_file_of_the_handoff_keeps_a_home_path_a_user_name_an_email_or_a_token"),
    "tests/unit/test_remotion_studio_data.py": ("test_the_studio_work_copy_carries_the_sample_data_of_the_scene",),
    "tests/unit/test_presentation_render_domain.py": ("test_the_data_input_travels_with_the_props_into_a_render",),
}
#: Evidence of the real-runtime runs of Slice 22: each file must carry `verdict: PASSED` (or `result`). `FAILED` anywhere blocks the release.
REMOTION_REQUIRED_EVIDENCE = ("real-isolation.json", "real-render-happy.json", "real-render-faults.json", "real-render-hostile.json",
                              "real-studio.json", "real-studio-late.json", "migration.json")
#: Evidence that must exist (measurements, no verdict).
REMOTION_MEASUREMENTS = ("real-install.json", "latency.json", "release-journey.json", "perf-render-happy.json", "perf-studio-early.json",
                         "perf-studio-late.json", "perf-release-journey.json", "privacy_sweep.py")
#: Sections the release report must have, by heading text.
REMOTION_REPORT_SECTIONS = ("## Verdict", "## Slice status", "## Evidence index", "## Contract index", "## Operator runbook", "## Performance",
                            "## Migration and rollback", "## No fallback and privacy boundary", "## Residual risks", "## Human checks",
                            "## What the Human must restart", "## Remotion licence")


def remotion_release_findings(root: Path = ROOT) -> list[str]:
    """Findings (an empty list is a pass) of the Remotion release gate that need no model and no browser: the release tests exist, the
    real-runtime evidence of Slice 22 is committed and PASSED, the report has its sections, and the committed handoff passes the privacy sweep."""

    found: list[str] = []
    for relative, names in REMOTION_REQUIRED_TESTS.items():
        path = root / relative
        if not path.is_file():
            found.append(f"missing release test file {relative}")
            continue
        text = path.read_text(encoding="utf-8")
        for name in names:
            if f"def {name}(" not in text:
                found.append(f"{relative} lost {name}")
    evidence = root / "tasks" / "jarvis-remotion-presentation-integration" / "slices" / "22-end-to-end-release" / "evidence"
    for name in REMOTION_REQUIRED_EVIDENCE:
        path = evidence / name
        if not path.is_file():
            found.append(f"missing release evidence {name}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            found.append(f"release evidence {name} is not JSON")
            continue
        verdict = data.get("verdict") or data.get("result")
        if verdict != "PASSED":
            found.append(f"release evidence {name} has verdict {verdict!r}, expected 'PASSED'")
    for name in REMOTION_MEASUREMENTS:
        if not (evidence / name).is_file():
            found.append(f"missing release measurement {name}")
    journey = evidence / "release-journey.json"
    if journey.is_file():
        steps = {step.get("step", "") for step in json.loads(journey.read_text(encoding="utf-8")).get("steps", [])}
        for needed in ("1_assemble", "4a_source_edit", "4b_source_edit", "5_export_mp4", "5_export_still", "5_export_pdf", "6_import", "7b_scene_promotion",
                       "7c_presentation_promotion", "8b_newer_version_trial"):
            if not any(step.startswith(needed) for step in steps):
                found.append(f"the release journey evidence has no step {needed}")
    report = root / "docs" / "remotion-integration-release.md"
    if not report.is_file():
        found.append("docs/remotion-integration-release.md is missing")
    else:
        text = report.read_text(encoding="utf-8")
        for heading in REMOTION_REPORT_SECTIONS:
            if heading not in text:
                found.append(f"the release report has no section {heading!r}")
        if re.search(r"\bTODO\b|\bTBD\b|\bFIXME\b", text):
            found.append("the release report still has a TODO / TBD / FIXME")
    sweep = evidence / "privacy_sweep.py"
    if sweep.is_file():
        spec = importlib.util.spec_from_file_location("remotion_release_privacy_sweep", sweep)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        leaks = module.sweep(module.TASK) if module.TASK == root / "tasks" / "jarvis-remotion-presentation-integration" else {}
        if leaks:
            found.append(f"the privacy sweep of the handoff finds {sorted(leaks)[:5]}")
    return found


#: Fichiers du paquet `jarvis/` autorisés à appeler `subprocess.run(` (revus, liste d'arguments, jamais de shell). La
#: règle d'origine (« aucun `subprocess.run` ») était périmée depuis l'arrivée de Remotion, de la capture et de la CLI du
#: cerveau, et la CI qui l'exécutait n'avait jamais tourné : la Slice 10 la remplace par cette liste revue. Un nouveau
#: fichier est un constat jusqu'à sa revue ; `os.system(` et `shell=True` restent interdits partout.
SUBPROCESS_RUN_REVIEWED = frozenset({
    "jarvis/adapters/knowledge_codegraph.py",      # outil d'indexation, liste d'arguments fixe
    "jarvis/adapters/process_tree.py",             # `ps -o lstart=` (identité d'un PID hors Windows)
    "jarvis/adapters/remotion_media_tools.py",     # ffprobe du compositor Remotion
    "jarvis/adapters/remotion_render_runner.py",   # rendu Remotion (Node privé), recherche d'orphelins par job_id
    "jarvis/adapters/screen_capture.py",           # FFmpeg de la capture (exclu du paquet Presentation)
    "jarvis/runtime/barehands_replay.py",          # rejeu Barehands (développement)
    "jarvis/runtime/brain_cli.py",                 # `claude --version` / `claude auth status --json`
})


#: Outillage de mesure hors du chemin d'exécution (banc locuteur, voir `main`) : `subprocess.run(` y est permis,
#: `os.system(` et `shell=True` non.
BENCHMARK_TOOLING = frozenset({"jarvis/runtime/speaker_benchmark.py", "jarvis/runtime/speaker_benchmark_fixtures.py"})


def execution_primitive_findings(root: Path = ROOT) -> list[str]:
    """`os.system(` / `shell=True` interdits dans `jarvis/` ; `subprocess.run(` seulement dans les fichiers revus."""

    found = []
    for path in sorted((root / "jarvis").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        for needle in ("os.system(", "shell=True"):
            if needle in source:
                found.append(f"dangerous execution primitive {needle} in {relative}")
        if "subprocess.run(" in source and relative not in SUBPROCESS_RUN_REVIEWED | BENCHMARK_TOOLING:
            found.append(f"subprocess.run( in {relative}, not in the reviewed list SUBPROCESS_RUN_REVIEWED (review it, then add it)")
    for relative in sorted(SUBPROCESS_RUN_REVIEWED):
        path = root / relative
        if not path.is_file() or "subprocess.run(" not in path.read_text(encoding="utf-8"):
            found.append(f"stale entry {relative} in SUBPROCESS_RUN_REVIEWED (file gone or no subprocess.run any more)")
    return found


#: Outils que le cerveau du produit ne doit JAMAIS recevoir (Slice 04, `docs/product-capabilities.md`).
PRODUCT_FORBIDDEN_TOOLS = ("Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "REPL")
#: Outils que le paquet possède : en produit installé, jamais résolus sur le PATH (Slice 06).
PACKAGE_OWNED_TOOLS = ("node", "npm", "npx", "python", "py", "ffmpeg", "ffprobe")
#: Composants exclus du paquet Presentation qui ne doivent jamais revenir dans le verrou des roues (HV-PACKAGE-03..06).
#: `mediapipe` est la roue Python : le Bare Hands natif n'en a pas besoin, il tourne dans la page sur les assets web
#: MediaPipe que le paquet livre à part (`browser_assets`, D5, `browser_asset_findings`).
EXCLUDED_WHEELS = ("openwakeword", "onnxruntime", "imageio-ffmpeg", "pvporcupine", "sherpa-onnx", "mediapipe")
#: Instantanés amont AGPL-3.0-or-later : exclus de TOUS les canaux du paquet, sans exception (HV-PACKAGE-06).
AGPL_SNAPSHOTS = ("barehands", "ai-visualizer")


def product_release_findings(root: Path = ROOT) -> list[str]:
    """Garde de l'édition produit (Slice 10, étape 9) : capacités interdites revenues, ou repli sur le PATH."""

    sys.path.insert(0, str(root))
    try:
        from jarvis import private_runtime as PR
        from jarvis.domain.agent_capabilities import agent_capability_policy
        from jarvis.domain.product_edition import PRODUCT_EDITIONS, ProductEdition, resolve_product_edition
        from jarvis.domain.workspace_board import BoardKind
    finally:
        sys.path.pop(0)
    found: list[str] = []
    edition = PRODUCT_EDITIONS[ProductEdition.PRESENTATION]
    if edition.available_board_kinds != (BoardKind.PRESENTATION,) or edition.default_board_kind is not BoardKind.PRESENTATION:
        found.append(f"presentation edition offers Board kinds {[k.value for k in edition.available_board_kinds]}")
    if edition.developer_surfaces:
        found.append("presentation edition shows developer surfaces by default")
    if resolve_product_edition({}, installed_default=ProductEdition.PRESENTATION).edition is not ProductEdition.PRESENTATION:
        found.append("an installed product does not default to the presentation edition")
    policy = agent_capability_policy(ProductEdition.PRESENTATION)
    if not policy.confined or policy.permission_mode != "dontAsk":
        found.append(f"presentation agents are not confined (confined={policy.confined}, mode={policy.permission_mode})")
    leaked = sorted(set(policy.native_tools) & set(PRODUCT_FORBIDDEN_TOOLS))
    if leaked:
        found.append(f"presentation agents receive forbidden native tools {leaked}")
    undeclared = sorted(set(PRODUCT_FORBIDDEN_TOOLS) - set(policy.forbidden_native_tools))
    if undeclared:
        found.append(f"presentation agents do not deny {undeclared} in --disallowedTools")
    if policy.agent_clis != ("claude",) or policy.chrome or policy.debug_console or policy.self_development:
        found.append("presentation agents regained Codex, --chrome, the debug console or self-development")
    with tempfile.TemporaryDirectory(prefix="jarvis-release-") as empty:
        layout = PR.PackageLayout(Path(empty))  # a package whose runtimes are missing
        for tool in PACKAGE_OWNED_TOOLS:
            if tool not in PR.OWNED_TOOLS:
                found.append(f"{tool} is not owned by the package (private_runtime.OWNED_TOOLS)")
            resolved = PR.which(tool, layout=layout, fallback=lambda name: f"PATH:{name}")
            if resolved is not None:
                found.append(f"installed product resolves {tool} outside its package: {resolved}")
    lock = (root / "packaging" / "windows" / "requirements.lock").read_text(encoding="utf-8")
    # Names normalised as pip does (PEP 503: case, `-`, `_`, `.`), and variants of the same project caught by prefix
    # (`onnxruntime-gpu`, `onnxruntime-directml`, `sherpa_onnx`) (QA S10 m5).
    locked = {re.sub(r"[-_.]+", "-", match.group(1)).lower()
              for match in re.finditer(r"(?m)^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:==|===|>=|~=|@)", lock)}
    for name in EXCLUDED_WHEELS:
        canonical = re.sub(r"[-_.]+", "-", name).lower()
        hits = sorted(entry for entry in locked if entry == canonical or entry.startswith(canonical + "-"))
        if hits:
            found.append(f"excluded component {name} is back in packaging/windows/requirements.lock ({', '.join(hits)})")
    found += internal_lock_findings(root)
    found += browser_asset_findings(root)
    return found


def browser_asset_findings(root: Path = ROOT) -> list[str]:
    """Bare Hands natif (D5) : chaque canal livre exactement la liste blanche MediaPipe du produit
    (`barehands_test_mode.ASSETS`), et les instantanés amont AGPL restent exclus de chaque canal."""

    path = root / "packaging" / "windows" / "third_party_policy.json"
    if not path.is_file():
        return []
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"packaging/windows/third_party_policy.json unreadable: {exc}"]
    sys.path.insert(0, str(root))
    try:
        from jarvis.runtime.barehands_test_mode import ASSETS
    finally:
        sys.path.pop(0)
    excluded = {item.get("id"): item for item in policy.get("excluded") or [] if isinstance(item, dict)}
    found = [f"{name} (AGPL) is not excluded from every channel of the package" for name in AGPL_SNAPSHOTS
             if name not in excluded or "channels" in excluded[name]]
    entry = (policy.get("browser_assets") or {}).get("mediapipe-tasks-vision")
    if not isinstance(entry, dict) or entry.get("status") != "bundled":
        return found + ["mediapipe-tasks-vision is not bundled: native Bare Hands would be assets_missing in the installed product (D5)"]
    if "channels" in entry:
        found.append(f"mediapipe-tasks-vision is reserved to channels {entry['channels']}, D5 ships it in every channel")
    if set(entry.get("files") or {}) != set(ASSETS):
        found.append("the bundled MediaPipe files are not exactly the allowlist jarvis/runtime/barehands_test_mode.py::ASSETS")
    return found


def internal_lock_findings(root: Path = ROOT) -> list[str]:
    """Build interne (HD-V12-01) : chaque roue de `requirements-internal.lock` est réservée au canal interne par la
    politique (`channels: ["internal"]`) ; aucune ne double une roue de la production."""

    windows = root / "packaging" / "windows"
    path = windows / "requirements-internal.lock"
    if not path.is_file():
        return []
    def names(text: str) -> set[str]:
        return {re.sub(r"[-_.]+", "-", match.group(1)).lower()
                for match in re.finditer(r"(?m)^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==", text)}
    internal = names(path.read_text(encoding="utf-8"))
    production = names((windows / "requirements.lock").read_text(encoding="utf-8"))
    try:
        policy = json.loads((windows / "third_party_policy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"packaging/windows/third_party_policy.json unreadable: {exc}"]
    declared = {re.sub(r"[-_.]+", "-", name).lower(): entry for name, entry in (policy.get("python_packages") or {}).items()}
    found = [f"internal wheel {name} is also in the production lock" for name in sorted(internal & production)]
    found += [f"internal wheel {name} is not reserved to the internal channel by the policy"
              for name in sorted(internal) if (declared.get(name) or {}).get("channels") != ["internal"]]
    return found


#: Phrase exacte de `ARTIFACT_INFO.json` qui renvoie aux informations de release générées.
ARTIFACT_INFO_POINTER = "generated by scripts/release_info.py next to each built installer"


def artifact_info_findings(root: Path = ROOT) -> list[str]:
    """`ARTIFACT_INFO.json` décrit la version de `pyproject.toml` (Slice 00 E7 : il était resté à 0.1.0-rc1)."""

    project = re.search(r'(?m)^version\s*=\s*"([^"]+)"', (root / "pyproject.toml").read_text(encoding="utf-8"))
    try:
        info = json.loads((root / "ARTIFACT_INFO.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"ARTIFACT_INFO.json unreadable: {exc}"]
    found = []
    if not project or info.get("version") != project[1]:
        found.append(f"ARTIFACT_INFO.json version {info.get('version')!r} differs from pyproject {project[1] if project else None!r}")
    if info.get("release_info") != ARTIFACT_INFO_POINTER:
        found.append("ARTIFACT_INFO.json does not point at the generated release info")
    return found


def run_test_gate() -> None:
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "release_test_gate.py"), "--suite", "all"], cwd=ROOT,
                            check=False)
    if result.returncode:
        fail("test gate failed (scripts/release_test_gate.py --suite all, known failures: tests/known_failures.json)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Release verifier (static gates; --with-tests also runs the test gate)")
    parser.add_argument("--with-tests", action="store_true",
                        help="also run scripts/release_test_gate.py --suite all (the CI runs the suites as their own jobs)")
    args = parser.parse_args(argv)
    if args.with_tests:
        run_test_gate()

    forbidden_core_imports = ("openai", "httpx", "sounddevice", "pynput")
    for path in (ROOT / "jarvis" / "core").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(name.split(".")[0] in forbidden_core_imports for name in names):
                fail(f"provider/runtime dependency leaked into core: {path}: {names}")

    # Outillage de mesure (banc d'essai des vérificateurs de locuteur, tâche 09
    # du handoff Solo Owner) : il relance `sys.executable` pour isoler un moteur
    # et interroge la synthèse vocale Windows, avec des listes d'arguments fixes
    # et jamais de shell. Il est hors du chemin d'exécution ; l'invariant vérifié
    # ci-dessous est exactement celui-là : personne d'autre que son point d'entrée
    # en ligne de commande (et les tests) ne le nomme, ni par un `import`, ni par
    # `importlib`, ni par un `-m`. La règle sur les primitives reste totale
    # partout ailleurs.
    tooling = {
        ROOT / "jarvis" / "runtime" / "speaker_benchmark.py",
        ROOT / "jarvis" / "runtime" / "speaker_benchmark_fixtures.py",
    }
    entry_points = {ROOT / "scripts" / "benchmark_speaker_verification.py"}
    missing = sorted(path.name for path in tooling | entry_points if not path.is_file())
    if missing:
        fail(f"benchmark tooling allow-list points at missing files: {missing}")
    tooling_modules = {f"jarvis.runtime.{path.stem}" for path in tooling}
    scanned = [
        path
        for root in (ROOT / "jarvis", ROOT / "scripts")
        for path in root.rglob("*.py")
        if path not in tooling and path not in entry_points and path != Path(__file__).resolve()
    ]
    for path in scanned:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(p for p in (_package_of(path, node.level), node.module or "") if p)
                names = [base] + [f"{base}.{a.name}" if base else a.name for a in node.names]
            else:
                continue
            if any(name in tooling_modules for name in names):
                fail(f"benchmark tooling imported by a production module: {path}")
        # `importlib.import_module(...)`, `__import__`, `subprocess -m …` : le
        # nom pointé ne peut apparaître que dans du code qui va le charger.
        if any(module in source for module in tooling_modules):
            fail(f"benchmark tooling named outside its allow-list: {path}")

    if {path.relative_to(ROOT).as_posix() for path in tooling} != BENCHMARK_TOOLING:
        fail("BENCHMARK_TOOLING and the benchmark allow-list of main() differ")
    for finding in execution_primitive_findings(ROOT):
        fail(finding)

    lock = json.loads((ROOT / "third_party" / "LOCK.json").read_text(encoding="utf-8"))
    if not lock["runtime_sources"]["barehands"]["commit"] or not lock["runtime_sources"]["ai-visualizer"]["commit"]:
        fail("unpinned runtime source")

    example = (ROOT / "config" / "jarvis.example.toml").read_text(encoding="utf-8")
    if "log_content = false" not in example:
        fail("privacy logging is not disabled by default")

    for finding in presentation_studio_findings():
        fail(f"presentation studio: {finding}")
    for finding in remotion_release_findings():
        fail(f"remotion release: {finding}")
    for finding in product_release_findings():
        fail(f"product edition: {finding}")
    for finding in artifact_info_findings():
        fail(f"artifact info: {finding}")

    print("Release verification passed.")


if __name__ == "__main__":
    main()
