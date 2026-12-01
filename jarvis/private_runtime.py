"""Runtimes privés du paquet Windows (`docs/windows-packaging.md`, Slice 06 de jarvis-presentation-edition-v1).

Contrat plateforme sous `jarvis/installation.py` : un produit installé (marqueur
`jarvis-product.json`) n'utilise JAMAIS un outil de développement trouvé sur le
PATH du poste (Python, Node/npm, FFmpeg). Il utilise les runtimes épinglés que le
paquet pose à côté du code :

    <dossier d'installation>/
        app/                    CODE_ROOT : paquet `jarvis/` + marqueur `jarvis-product.json`
        runtime/python/         Python embarquable épinglé (+ `Lib/site-packages` verrouillé)
        runtime/node/           Node.js épinglé (npm livré avec lui)
        (macOS, Slice 08 V1.2, non supporté avant HV-V12-MAC-01 : `runtime/python/bin/python3`,
         `runtime/python/lib/python3.X/site-packages`, `runtime/node/bin/node` ; voir `docs/macos-portability.md`)
        runtime-manifest.json   manifeste machine (versions, empreintes, composants exclus, canal)
        licenses/, third-party-manifest.json
        models/wake-word/       build INTERNE seulement (HD-V12-01) : modèles openWakeWord épinglés
        assets/barehands/       les deux canaux (D5) : assets MediaPipe de la liste blanche du Bare Hands natif

- **Développement** (pas de marqueur) : `which` = `shutil.which`, rien ne change
  (`setup.ps1`, `.venv`, PATH du développeur).
- **Produit installé** : `which("node")` = `runtime/node/node.exe` du paquet ou
  `None` (jamais le PATH : un Node absent est une installation à réparer, pas un
  outil à chercher ailleurs). `npm`/`npx` : toujours `None` (le runner lance
  `node npm-cli.js` à côté de ce Node). `ffmpeg` : celui du paquet seulement si le
  manifeste le déclare livré (édition `presentation` : exclu, licence GPL). Tout
  autre nom (CLI Claude Code, navigateur sous Linux) reste résolu sur le PATH :
  ce sont des dépendances externes déclarées comme telles dans le manifeste.
- `child_path` place `runtime/node` en tête du PATH des processus enfants, pour
  qu'un `node` cherché par npm ou Remotion soit le Node privé.

**Canal du build** (`product.channel` du manifeste, `docs/windows-packaging.md` › *Canaux*) : `production`
(défaut ; un manifeste sans canal, ceux de la V1, en est un) ou `internal` (HD-V12-01 : openWakeWord, onnxruntime et
leurs modèles CC BY-NC-SA 4.0, usage interne non commercial). `verify_package` refuse un paquet de production qui
porterait l'un d'eux (`channel_problems`).

Lecture seule ; aucune écriture. Le hachage complet (`verify_runtimes`) n'est
fait qu'à la demande (diagnostic, réparation), jamais au démarrage.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil

from jarvis.installation import CODE_ROOT, HostPlatform, host_platform, read_product_marker

#: Nom du dossier du code dans le paquet : `CODE_ROOT` d'un produit installé.
APP_DIR = "app"
RUNTIME_DIR = "runtime"
PYTHON_DIR = "python"
NODE_DIR = "node"
FFMPEG_DIR = "ffmpeg"
#: Arbre des modèles livrés (build interne seulement) et son sous-dossier du mot de réveil.
MODELS_DIR = "models"
WAKE_MODELS_SUBDIR = "wake-word"
#: Arbre des assets web livrés (les deux canaux) et son sous-dossier Bare Hands : la liste blanche MediaPipe de
#: `jarvis/runtime/barehands_test_mode.py::ASSETS`, rangée comme le dossier vendor d'un checkout (décision D5).
ASSETS_DIR = "assets"
BAREHANDS_ASSETS_SUBDIR = "barehands"
#: Canaux de build (HD-V12-01). Un manifeste sans `product.channel` est de production.
CHANNEL_PRODUCTION = "production"
CHANNEL_INTERNAL = "internal"
CHANNELS = (CHANNEL_PRODUCTION, CHANNEL_INTERNAL)
#: Modules réservés au build interne : leur présence dans un paquet de production est un refus de `verify_package`.
INTERNAL_ONLY_MODULES = ("openwakeword", "onnxruntime")
RUNTIME_MANIFEST = "runtime-manifest.json"
RUNTIME_MANIFEST_SCHEMA = "jarvis.runtime-manifest"
RUNTIME_MANIFEST_VERSION = 1
#: Noms jamais résolus sur le PATH en produit installé (le paquet fournit ou rien).
OWNED_TOOLS = frozenset({"node", "node.exe", "npm", "npm.cmd", "npx", "npx.cmd", "ffmpeg", "ffmpeg.exe", "ffprobe",
                         "ffprobe.exe", "python", "python.exe", "python3", "py", "py.exe"})


#: Valeur par défaut des paramètres `layout` : le paquet de CE processus (`package_layout()`) ; `None` = développement.
PROCESS = object()


class RuntimeProblemCode(StrEnum):
    MANIFEST_MISSING = "runtime_manifest_missing"
    MANIFEST_INVALID = "runtime_manifest_invalid"
    RUNTIME_MISSING = "private_runtime_missing"
    INTEGRITY_FAILED = "private_runtime_integrity_failed"


@dataclass(frozen=True, slots=True)
class RuntimeProblem:
    code: RuntimeProblemCode
    component: str
    detail: str

    def to_payload(self) -> dict:
        return {"code": self.code.value, "component": self.component, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class PackageLayout:
    """Emplacements du paquet, dérivés du seul dossier d'installation (`CODE_ROOT.parent`).

    `platform` choisit la disposition des exécutables : Windows (et `OTHER`, inchangé) `python.exe`, `node.exe`,
    `Lib/site-packages` ; macOS `bin/python3`, `bin/node`, `lib/python3.X/site-packages` (runtimes POSIX épinglés,
    `packaging/macos/runtimes.json`). Les arbres suivis par le manifeste ne changent pas.
    """

    install_root: Path
    platform: HostPlatform = field(default_factory=host_platform)

    @property
    def posix(self) -> bool:
        return self.platform is HostPlatform.MACOS

    @property
    def _exe_suffix(self) -> str:
        return "" if self.posix else ".exe"

    @property
    def app(self) -> Path:
        return self.install_root / APP_DIR

    @property
    def python_dir(self) -> Path:
        return self.install_root / RUNTIME_DIR / PYTHON_DIR

    @property
    def python_exe(self) -> Path:
        return self.python_dir / "bin" / "python3" if self.posix else self.python_dir / "python.exe"

    @property
    def node_dir(self) -> Path:
        return self.install_root / RUNTIME_DIR / NODE_DIR

    @property
    def node_bin_dir(self) -> Path:
        """Dossier mis en tête du PATH des enfants : `node/` (Windows), `node/bin/` (macOS)."""

        return self.node_dir / "bin" if self.posix else self.node_dir

    @property
    def node_exe(self) -> Path:
        return self.node_bin_dir / f"node{self._exe_suffix}"

    @property
    def ffmpeg_exe(self) -> Path:
        return self.install_root / RUNTIME_DIR / FFMPEG_DIR / f"ffmpeg{self._exe_suffix}"

    @property
    def site_packages(self) -> Path:
        if not self.posix:
            return self.python_dir / "Lib" / "site-packages"
        # `lib/python3.X/site-packages` : la mineure vient du runtime livré ; sans lui, un chemin qui n'existe pas
        # (les vérifications de présence restent fausses, jamais une autre arborescence devinée).
        # Plus haute mineure par valeur numérique (`python3.14` après `python3.9`), jamais par ordre alphabétique.
        found = [(int(minor), path) for path in self.python_dir.glob("lib/python3.*/site-packages")
                 if (minor := path.parent.name.removeprefix("python3.")).isdigit()]
        return max(found)[1] if found else self.python_dir / "lib" / "python3" / "site-packages"

    @property
    def wake_models_dir(self) -> Path:
        """`models/wake-word` : modèles openWakeWord livrés par un build interne (absent en production)."""

        return self.install_root / MODELS_DIR / WAKE_MODELS_SUBDIR

    @property
    def barehands_assets_dir(self) -> Path:
        """`assets/barehands` : assets MediaPipe du Bare Hands natif, lus par `barehands_test_mode.vendor_root`."""

        return self.install_root / ASSETS_DIR / BAREHANDS_ASSETS_SUBDIR

    @property
    def manifest_path(self) -> Path:
        return self.install_root / RUNTIME_MANIFEST

    def manifest(self) -> dict | None:
        """Le manifeste validé, `None` s'il manque ; `ValueError` s'il est illisible ou d'un autre schéma."""

        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ValueError(f"{RUNTIME_MANIFEST} illisible ({type(exc).__name__})") from exc
        if (not isinstance(payload, dict) or payload.get("schema") != RUNTIME_MANIFEST_SCHEMA
                or payload.get("schema_version") != RUNTIME_MANIFEST_VERSION):
            raise ValueError(f"{RUNTIME_MANIFEST} : schéma attendu {RUNTIME_MANIFEST_SCHEMA!r} v{RUNTIME_MANIFEST_VERSION}")
        _check_manifest_shape(payload)
        return payload

    def ships(self, component: str) -> bool:
        """Vrai si le manifeste déclare ce runtime livré (`runtimes.<component>`) ; faux sans manifeste lisible."""

        try:
            manifest = self.manifest()
        except ValueError:
            return False
        return bool(manifest and isinstance(manifest.get("runtimes"), dict) and component in manifest["runtimes"])

    def tool(self, name: str) -> str | None:
        """Chemin d'un outil possédé par le paquet, ou `None` : jamais le PATH pour ces noms."""

        key = name.lower().removesuffix(".exe")
        if key == "node":
            path = self.node_exe
        elif key in {"ffmpeg", "ffprobe"} and self.ships("ffmpeg"):
            path = self.ffmpeg_exe.with_name(f"{key}{self._exe_suffix}")
        elif key in {"python", "python3"}:
            path = self.python_exe
        else:
            return None
        return str(path) if path.is_file() else None


def _package_relative(value: object) -> bool:
    """Chemin relatif non vide qui reste dans le dossier d'installation (ni absolu, ni lecteur, ni `..`)."""

    if not isinstance(value, str) or not value.strip():
        return False
    text = value.replace("\\", "/")
    parts = text.split("/")
    return not text.startswith("/") and ":" not in text and all(part not in ("", ".", "..") for part in parts)


def _check_manifest_shape(payload: dict) -> None:
    """Forme des blocs lus par le diagnostic et `verify_runtimes` : `ValueError` (donc `runtime_manifest_invalid`),
    jamais une `AttributeError` au démarrage de Core sur une entrée qui n'est pas un objet."""

    runtimes = payload.get("runtimes", {})
    if not isinstance(runtimes, dict):
        raise ValueError(f"{RUNTIME_MANIFEST} : `runtimes` n'est pas un objet")
    for name, entry in runtimes.items():
        if not isinstance(entry, dict):
            raise ValueError(f"{RUNTIME_MANIFEST} : `runtimes.{name}` n'est pas un objet")
        for key in ("root", "executable"):
            if not _package_relative(entry.get(key)):
                raise ValueError(f"{RUNTIME_MANIFEST} : `runtimes.{name}.{key}` n'est pas un chemin relatif au paquet")
    if not isinstance(payload.get("product", {}), dict):
        raise ValueError(f"{RUNTIME_MANIFEST} : `product` n'est pas un objet")
    excluded = payload.get("excluded", [])
    if not isinstance(excluded, list) or not all(isinstance(entry, dict) for entry in excluded):
        raise ValueError(f"{RUNTIME_MANIFEST} : `excluded` n'est pas une liste d'objets")


def layout_for(code_root: Path) -> PackageLayout | None:
    """Le paquet de ce code s'il tourne comme produit installé, sinon `None` (checkout de développement).

    Le marqueur fait foi (`read_product_marker`, `ConfigurationError` s'il est illisible) ; le paquet est le parent de
    `CODE_ROOT`. Un marqueur posé hors d'un dossier `app/` reste un produit installé : ses runtimes sont alors absents
    et le diagnostic le dit (`private_runtime_missing`), sans jamais retomber sur le PATH.
    """

    root = Path(code_root)
    if read_product_marker(root) is None:
        return None
    return PackageLayout(root.parent)


@lru_cache(maxsize=1)
def package_layout() -> PackageLayout | None:
    """`layout_for(CODE_ROOT)`, lu une fois par processus (le marqueur ne change pas sous un processus vivant)."""

    return layout_for(CODE_ROOT)


def which(name: str, *, layout: object = PROCESS,
          fallback: Callable[[str], str | None] = shutil.which) -> str | None:
    """`shutil.which` en développement ; en produit installé, les outils possédés par le paquet seulement."""

    current = package_layout() if layout is PROCESS else layout
    if current is None:
        return fallback(name)
    if name.lower() in OWNED_TOOLS:
        return current.tool(name)
    return fallback(name)


def child_path(path_value: str, *, layout: object = PROCESS) -> str:
    """PATH d'un processus enfant : en produit installé, `runtime/node` d'abord ; inchangé en développement."""

    current = package_layout() if layout is PROCESS else layout
    if current is None:
        return path_value
    head = str(current.node_bin_dir)
    parts = [part for part in str(path_value or "").split(os.pathsep) if part]
    return os.pathsep.join([head, *[p for p in parts if os.path.normcase(p) != os.path.normcase(head)]])


def missing_tool_hint(tool: str, *, layout: object = PROCESS) -> str:
    """Fin de phrase des refus « outil absent » : réinstaller le produit, ou l'installer sur le PATH en développement."""

    current = package_layout() if layout is PROCESS else layout
    if current is None:
        return f"{tool} was not found on PATH; install it, Jarvis does not"
    return f"the private {tool} runtime of this Jarvis installation is missing; repair or reinstall Jarvis"


# ---------------------------------------------------------------------- empreintes

def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_tree(root: Path) -> Iterable[tuple[str, Path]]:
    """(chemin relatif POSIX, chemin) de chaque fichier sous `root`, trié ; aucun lien suivi."""

    rows: list[tuple[str, Path]] = []
    stack = [Path(root)]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.is_file(follow_symlinks=False):
                    rows.append((path.relative_to(root).as_posix(), path))
    return sorted(rows)


def tree_sha256(root: Path, *, exclude: frozenset[str] = frozenset()) -> tuple[str, int]:
    """Empreinte d'un arbre (chemins relatifs + contenu) et nombre de fichiers ; indépendante du dossier d'installation."""

    digest = hashlib.sha256()
    count = 0
    for relative, path in iter_tree(root):
        if relative in exclude:
            continue
        digest.update(f"{relative}\0{file_sha256(path)}\n".encode("utf-8"))
        count += 1
    return digest.hexdigest(), count


# ---------------------------------------------------------------------- diagnostic

def diagnostics(layout: object = PROCESS) -> dict:
    """Bloc `runtimes` de `/v1/health` et du journal de démarrage : présence et versions, sans hachage ni chemin absolu."""

    current = package_layout() if layout is PROCESS else layout
    if current is None:
        return {"mode": "development", "source": "path"}
    payload: dict = {"mode": "installed", "source": "package"}
    try:
        manifest = current.manifest()
    except ValueError as exc:
        return payload | {"status": "invalid", "problems": [RuntimeProblem(
            RuntimeProblemCode.MANIFEST_INVALID, "manifest", str(exc)).to_payload()]}
    if manifest is None:
        return payload | {"status": "invalid", "problems": [RuntimeProblem(
            RuntimeProblemCode.MANIFEST_MISSING, "manifest", f"{RUNTIME_MANIFEST} absent").to_payload()]}
    runtimes = manifest.get("runtimes") if isinstance(manifest.get("runtimes"), dict) else {}
    problems = [problem.to_payload() for problem in _presence_problems(current, runtimes)]
    return payload | {"status": "ok" if not problems else "degraded",
                      "edition": (manifest.get("product") or {}).get("edition"),
                      "channel": package_channel(manifest),
                      "version": (manifest.get("product") or {}).get("version"),
                      "runtimes": {name: (entry or {}).get("version") for name, entry in sorted(runtimes.items())},
                      "excluded": sorted((entry or {}).get("id") for entry in manifest.get("excluded") or [] if entry),
                      "problems": problems}


def runtime_reserve(block: object) -> str | None:
    """Réserve à porter par `/v1/health` et le journal quand les runtimes du paquet sont cassés, sinon `None`.

    `block` est le dict rendu par `diagnostics()` : `None` en développement et quand le statut est `ok`.
    La phrase nomme chaque problème (composant + code), sans chemin.
    """

    if not isinstance(block, Mapping) or block.get("status") not in ("degraded", "invalid"):
        return None
    problems = [problem for problem in block.get("problems") or [] if isinstance(problem, Mapping)]
    named = ", ".join(f"{problem.get('component')}: {problem.get('code')}" for problem in problems) or "unknown problem"
    return f"private runtimes {block['status']} ({named}); repair or reinstall Jarvis"


def _presence_problems(layout: PackageLayout, runtimes: Mapping[str, Mapping]) -> list[RuntimeProblem]:
    problems: list[RuntimeProblem] = []
    for name, entry in sorted(runtimes.items()):
        executable = (entry or {}).get("executable")
        if not executable or not (layout.install_root / executable).is_file():
            problems.append(RuntimeProblem(RuntimeProblemCode.RUNTIME_MISSING, name, f"{executable or name} absent"))
    return problems


def verify_runtimes(layout: PackageLayout) -> list[RuntimeProblem]:
    """Vérification complète (à la demande) : chaque runtime présent et son arbre égal à l'empreinte du manifeste."""

    try:
        manifest = layout.manifest()
    except ValueError as exc:
        return [RuntimeProblem(RuntimeProblemCode.MANIFEST_INVALID, "manifest", str(exc))]
    if manifest is None:
        return [RuntimeProblem(RuntimeProblemCode.MANIFEST_MISSING, "manifest", f"{RUNTIME_MANIFEST} absent")]
    runtimes = manifest.get("runtimes") if isinstance(manifest.get("runtimes"), dict) else {}
    problems = _presence_problems(layout, runtimes)
    missing = {problem.component for problem in problems}
    for name, entry in sorted(runtimes.items()):
        if name in missing:
            continue
        root = layout.install_root / str(entry.get("root") or "")
        expected = entry.get("tree_sha256")
        actual, _count = tree_sha256(root)
        if actual != expected:
            problems.append(RuntimeProblem(RuntimeProblemCode.INTEGRITY_FAILED, name,
                                           f"tree sha256 {actual[:12]}… differs from the manifest"))
    return problems


#: Racine d'un paquet : ce qui appartient à un arbre suivi par le manifeste.
LICENSES_DIR = "licenses"
THIRD_PARTY_MANIFEST = "third-party-manifest.json"


def package_digest(manifest: Mapping) -> str:
    """Empreinte du paquet entier : celle du manifeste canonique (qui porte les empreintes de chaque arbre)."""

    return hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def unexpected_entries(install_root: Path, manifest: Mapping) -> list[str]:
    r"""Ce qui n'appartient à aucun arbre suivi : à la racine du paquet, et directement sous `runtime\` hors des
    runtimes du manifeste (les arbres suivis eux-mêmes sont comparés par empreinte)."""

    root = Path(install_root)
    top = {APP_DIR, RUNTIME_DIR, LICENSES_DIR, RUNTIME_MANIFEST, THIRD_PARTY_MANIFEST}
    if isinstance(manifest.get("models"), dict):  # arbre suivi seulement si le manifeste le déclare (build interne)
        top.add(MODELS_DIR)
    if isinstance(manifest.get("assets"), dict):  # idem : un paquet d'avant D5 n'en a pas
        top.add(ASSETS_DIR)
    found = [entry.name for entry in root.iterdir() if entry.name not in top]
    roots = {str(entry.get("root", "")).replace("\\", "/").rstrip("/").split("/")[-1]
             for entry in (manifest.get("runtimes") or {}).values() if isinstance(entry, dict)}
    runtime = root / RUNTIME_DIR
    if runtime.is_dir():
        found += [f"{RUNTIME_DIR}/{entry.name}" for entry in runtime.iterdir() if entry.name not in roots]
    return sorted(found)


def package_channel(manifest: Mapping) -> str:
    """Canal déclaré par le manifeste ; absent = `production` (paquets V1). Une valeur inconnue est rendue telle quelle."""

    product = manifest.get("product") if isinstance(manifest.get("product"), Mapping) else {}
    channel = product.get("channel", CHANNEL_PRODUCTION)
    return channel if isinstance(channel, str) else repr(channel)


def channel_problems(install_root: Path, manifest: Mapping, *, platform: HostPlatform | None = None) -> list[str]:
    """Écarts au canal du paquet (HD-V12-01) : un paquet de production ne porte NI openWakeWord, NI onnxruntime, NI
    modèle du mot de réveil, ni composant que le manifeste tiers réserve à un autre canal. Lu sur le disque ET dans
    le manifeste tiers : une politique mal éditée au build ne suffit pas à faire passer un composant interne."""

    channel = package_channel(manifest)
    if channel not in CHANNELS:
        return [f"channel: canal inconnu {channel!r} (attendu : {', '.join(CHANNELS)})"]
    if channel != CHANNEL_PRODUCTION:
        return []
    root = Path(install_root)
    problems = []
    if isinstance(manifest.get("models"), dict) or (root / MODELS_DIR).exists():
        problems.append(f"production: modèles livrés ({MODELS_DIR}/) réservés au build interne (HD-V12-01)")
    site = PackageLayout(root, platform or host_platform()).site_packages
    for module in INTERNAL_ONLY_MODULES:
        if (site / module).exists() or any(site.glob(f"{module}-*.dist-info")):
            problems.append(f"production: {module} présent, réservé au build interne (HD-V12-01)")
    try:
        third_party = json.loads((root / THIRD_PARTY_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        third_party = {}  # capture : son absence ou son altération est dite par `verify_package` (empreinte)
    for component in third_party.get("components") or [] if isinstance(third_party, dict) else []:
        channels = component.get("channels") if isinstance(component, dict) else None
        if isinstance(channels, list) and CHANNEL_PRODUCTION not in channels:
            problems.append(f"production: {component.get('id')} réservé aux canaux {channels}")
    return problems


def verify_package(layout: PackageLayout) -> tuple[dict | None, list[str]]:
    """Vérification complète d'un paquet (build `verify`, installeur, réparation de la Slice 07).

    Rend `(manifeste, problèmes)` ; aucun problème = paquet intact. Recalcule chaque arbre suivi (`app`, `licenses`,
    `models` et `assets` s'ils sont déclarés, chaque runtime), l'empreinte du manifeste tiers et `package_sha256`, nomme tout fichier
    ou dossier en trop et tout écart au canal du paquet (`channel_problems`).
    Lecture seule ; un manifeste illisible est un problème, jamais une exception.
    """

    try:
        manifest = layout.manifest()
    except ValueError as exc:
        return None, [f"manifest: {RuntimeProblemCode.MANIFEST_INVALID.value} ({exc})"]
    if manifest is None:
        return None, [f"manifest: {RuntimeProblemCode.MANIFEST_MISSING.value} ({RUNTIME_MANIFEST} absent)"]
    root = layout.install_root
    problems = [f"{p.component}: {p.code.value} ({p.detail})" for p in verify_runtimes(layout)]
    tracked = [("app", APP_DIR), ("licenses", LICENSES_DIR)]
    if "models" in manifest:
        tracked.append(("models", MODELS_DIR))
    if "assets" in manifest:
        tracked.append(("assets", ASSETS_DIR))
    for key, sub in tracked:
        block = manifest.get(key)
        actual = tree_sha256(root / sub)[0] if (root / sub).is_dir() else ""
        if not isinstance(block, dict) or actual != block.get("tree_sha256"):
            problems.append(f"{key}: arbre modifié")
    third_party = root / THIRD_PARTY_MANIFEST
    if not third_party.is_file() or file_sha256(third_party) != manifest.get("third_party_manifest_sha256"):
        problems.append(f"{THIRD_PARTY_MANIFEST} modifié")
    problems += [f"{name}: fichier ou dossier inattendu" for name in unexpected_entries(root, manifest)]
    problems += channel_problems(root, manifest, platform=layout.platform)
    body = {key: value for key, value in manifest.items() if key != "package_sha256"}
    if package_digest(body) != manifest.get("package_sha256"):
        problems.append("package_sha256 ne correspond pas au manifeste")
    return manifest, problems
