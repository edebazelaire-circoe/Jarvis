"""La place de Bare Hands dans la page servie : édition × mode × assets (maestro-hands-welcome-open-pages, Slice 04b).

Contrat : `docs/barehands-contracts.md` § 1 › *Bare Hands dans l'édition produit* ; inventaire de l'édition produit :
`docs/control-center-shell.md` › *Product edition UI*. Ce fichier épingle la partie serveur et la partie pure :

- `barehands_test_mode.page_surface` : mode local → `developer` (rien ne change), mode assistant → `product` avec les
  modèles, `unavailable` sans eux ; l'édition n'y entre pas (elle décide seulement de montrer une surface `developer`) ;
- `ControlCenter.index` pose la valeur sur `<html data-barehands-surface>` pour chaque combinaison édition × mode ×
  assets, à côté du marquage d'édition, la journalise quand elle change, et sert la page même si le dossier des
  modèles est illisible ;
- le produit installé (marqueur, `assets/barehands` du paquet, aucune variable) : la page et la capacité `barehands`
  du PA lisent le même dossier et disent la même chose ;
- `JarvisBarehandsCore.pageOffer` (node) : la lecture du marquage, toute valeur inconnue = `developer`.

Le navigateur (roue, Réglages, contrôle du haut) : `test_barehands_product_edition_browser.py`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from jarvis.adapters.barehands_capability import ControlCenterBarehands
from jarvis.domain.symphonia_assistant import AssistantMode, AssistantModeConfig
from jarvis.runtime import barehands_test_mode as barehands
from jarvis.runtime.control_center import ControlCenter
from jarvis.runtime.journal import read_jsonl_tail

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "jarvis" / "runtime" / "control_center_barehands.js"
ASSISTANT = AssistantModeConfig(mode=AssistantMode.SYMPHONIA, symphonia_origin="http://127.0.0.1:18781", source="env")
LOCAL = AssistantModeConfig()


def install_assets(root: Path) -> None:
    for name in barehands.REQUIRED_ASSETS:
        relative, _ = barehands.ASSETS[name]
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"asset:" + name.encode())


def served(control: ControlCenter) -> str:
    return asyncio.run(control.index(None)).text


def html_tag(page: str) -> dict[str, str]:
    tag = re.search(r"<html [^>]*>", page).group(0)
    return dict(re.findall(r'(data-[a-z-]+)="([^"]*)"', tag))


def surface_events(runtime: Path) -> list[dict]:
    return [e for e in read_jsonl_tail(runtime / "trace.jsonl", limit=400) if e["kind"] == "barehands.page_surface"]


def test_the_surface_is_a_function_of_the_mode_and_the_assets_only():
    assert barehands.page_surface(assistant=False, assets_installed=True) == "developer"
    assert barehands.page_surface(assistant=False, assets_installed=False) == "developer"
    assert barehands.page_surface(assistant=True, assets_installed=True) == "product"
    assert barehands.page_surface(assistant=True, assets_installed=False) == "unavailable"
    assert barehands.PAGE_SURFACES == ("product", "developer", "unavailable")


def test_the_markup_writes_only_a_known_surface():
    page = f'<html lang="fr" {barehands.PAGE_SURFACE_PLACEHOLDER}>'
    assert barehands.page_surface_markup(page, "product") == '<html lang="fr" data-barehands-surface="product">'
    with pytest.raises(ValueError):
        barehands.page_surface_markup(page, "hidden")


@pytest.mark.parametrize("edition", ["presentation", "full"])
@pytest.mark.parametrize("assistant, assets, expected", [
    (True, True, "product"), (True, False, "unavailable"), (False, True, "developer"), (False, False, "developer"),
])
def test_the_served_page_carries_the_surface_for_every_edition_mode_and_assets(
        monkeypatch, tmp_path, edition, assistant, assets, expected):
    monkeypatch.setenv("JARVIS_PRODUCT_EDITION", edition)
    monkeypatch.delenv("JARVIS_DEVELOPER_MODE", raising=False)
    vendor = tmp_path / "vendor"
    if assets:
        install_assets(vendor)
    control = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path, barehands_vendor_root=vendor,
                            assistant=ASSISTANT if assistant else LOCAL)
    tag = html_tag(served(control))
    assert tag["data-barehands-surface"] == expected
    # L'édition reste la seule règle d'affichage : elle cache ou montre les surfaces `developer`, rien de plus.
    assert tag["data-product-edition"] == edition
    assert tag["data-developer-surfaces"] == ("hidden" if edition == "presentation" else "visible")
    assert "__JARVIS_BAREHANDS_SURFACE__" not in served(control)


def test_the_installed_product_page_and_the_pa_capability_read_the_same_packaged_assets(monkeypatch, tmp_path):
    """D5 + C3 : dans le produit installé, sans `JARVIS_BAREHANDS_VENDOR_DIR`, la page et la capacité `barehands` du
    PA résolvent `assets/barehands` du paquet. Paquet d'avant D5 : `unavailable` et capacité non annoncée ; paquet D5 :
    `product` et capacité annoncée."""

    from jarvis import private_runtime as PR
    from jarvis.installation import PRODUCT_MARKER, marker_payload

    monkeypatch.delenv(barehands.VENDOR_ENV, raising=False)
    # L'édition se lit sur le code de CE processus (un checkout) : celle du produit installé est posée ici.
    monkeypatch.setenv("JARVIS_PRODUCT_EDITION", "presentation")
    app = tmp_path / "Jarvis" / PR.APP_DIR
    app.mkdir(parents=True)
    (app / PRODUCT_MARKER).write_text(json.dumps(marker_payload()), encoding="utf-8")
    capability = ControlCenterBarehands(base_url="http://127.0.0.1:1", vendor_root=barehands.vendor_root(app))
    control = ControlCenter(runtime_root=tmp_path / "runtime", project_root=app, assistant=ASSISTANT)
    assert control.barehands_vendor_root == tmp_path / "Jarvis" / "assets" / "barehands"

    before = html_tag(served(control))
    assert before["data-barehands-surface"] == "unavailable" and capability.available() is False
    assert before["data-developer-surfaces"] == "hidden"

    install_assets(tmp_path / "Jarvis" / "assets" / "barehands")
    assert html_tag(served(control))["data-barehands-surface"] == "product" and capability.available() is True


def test_the_surface_is_journaled_when_it_changes_never_on_every_load(tmp_path):
    vendor = tmp_path / "vendor"
    install_assets(vendor)
    runtime = tmp_path / "runtime"
    control = ControlCenter(runtime_root=runtime, project_root=tmp_path, barehands_vendor_root=vendor, assistant=ASSISTANT)
    served(control)
    served(control)
    events = surface_events(runtime)
    assert len(events) == 1
    assert events[0]["level"] == "info"
    assert events[0]["data"] == {"surface": "product", "assistant_mode": "symphonia", "assets_installed": True,
                                 "missing": []}

    (vendor / barehands.ASSETS["models/hand_landmarker.task"][0]).unlink()
    assert html_tag(served(control))["data-barehands-surface"] == "unavailable"
    events = surface_events(runtime)
    assert len(events) == 2
    assert events[1]["level"] == "warning"
    assert events[1]["data"]["surface"] == "unavailable"
    assert events[1]["data"]["missing"] == ["models/hand_landmarker.task"]


def test_an_unreadable_assets_folder_still_serves_the_page_and_says_so(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    control = ControlCenter(runtime_root=runtime, project_root=tmp_path, barehands_vendor_root=tmp_path / "vendor",
                            assistant=ASSISTANT)

    def refuse(_root):
        raise PermissionError(13, "Permission denied", str(tmp_path / "vendor"))

    monkeypatch.setattr(barehands, "describe_assets", refuse)
    assert html_tag(served(control))["data-barehands-surface"] == "developer"
    events = [e for e in read_jsonl_tail(runtime / "trace.jsonl", limit=200)
              if e["kind"] == "barehands.page_surface_unreadable"]
    assert len(events) == 1 and events[0]["level"] == "error"
    assert events[0]["data"]["error_type"] == "PermissionError"


def test_the_page_reads_its_marking_and_falls_back_to_developer():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = (f"const C=require({json.dumps(str(CORE))});"
              "process.stdout.write(JSON.stringify({surfaces:C.PAGE_SURFACES,"
              "offers:['product','developer','unavailable','__JARVIS_BAREHANDS_SURFACE__',null,'hidden']"
              ".map(v=>C.pageOffer(v)),frozen:Object.isFrozen(C.pageOffer('unavailable'))}))")
    done = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["surfaces"] == list(barehands.PAGE_SURFACES), "the page and the server share one vocabulary"
    product, developer, unavailable, *unknown = out["offers"]
    assert product == {"surface": "product", "code": None, "note": "", "reason": ""}
    assert developer == {"surface": "developer", "code": None, "note": "", "reason": ""}
    assert unavailable["surface"] == "unavailable"
    assert unavailable["code"] == "barehands_assets_missing", "the PA capability's code for the same fact (C3)"
    assert unavailable["note"] == "modèles absents"
    assert unavailable["reason"] == "Les modèles de suivi des mains ne sont pas installés avec ce Maestro."
    assert all(offer == developer for offer in unknown), "an unmarked page is the page before Slice 04b"
    assert out["frozen"] is True
