"""Bare Hands dans l'édition produit, dans un vrai Chrome sans tête (maestro-hands-welcome-open-pages, Slice 04b).

Contrat : `docs/barehands-contracts.md` § 1 › *Bare Hands dans l'édition produit* ; inventaire :
`docs/control-center-shell.md` › *Product edition UI*. La page est celle que `ControlCenter.index` sert, marquée comme
le serveur la marque (`page_edition_markup`, puis `barehands_test_mode.page_surface_markup`) ; seul `fetch` est un
double (`_status_centre_browser.mjs`). Ce que ce fichier épingle, édition `presentation` :

- `product` (mode assistant, modèles installés) : la carte « Raccourcis et Bare Hands », la section ordinaire Bare
  Hands montrée et ouverte, les essais (`barehands_lab`) toujours cachés, Sélection › Bare Hands choisissable ;
- `developer` (mode local) : inchangé — « Raccourcis clavier », section cachée, Sélection › Bare Hands comme avant ;
- `unavailable` (mode assistant sans modèles) : Sélection › Bare Hands `aria-disabled` avec « modèles absents » et la
  phrase entière dans son nom ; un choix par la porte de la roue est refusé sans toucher la caméra, et le dit.

Captures : `JARVIS_S04B_SHOTS=<dossier>`. Se saute si Chrome ou node manque.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from jarvis.domain.product_edition import PRESENTATION_EDITION
from jarvis.runtime import barehands_test_mode as barehands
from jarvis.runtime.product_edition_env import page_edition_markup
from tests.unit.test_boards_card_browser import _chrome, _served_page
from tests.unit.test_novice_settings_browser import _settings

HARNESS = Path(__file__).parent / "_status_centre_browser.mjs"
SHOTS = os.environ.get("JARVIS_S04B_SHOTS")
PRESENTATION = PRESENTATION_EDITION.to_payload()
REASON = "Les modèles de suivi des mains ne sont pas installés avec ce Maestro."

CARDS = ("[...document.querySelectorAll('#settingsHubGrid [data-hub-category]')].map(c=>[c.dataset.hubCategory,"
         "c.querySelector('.set-hub-name').textContent])")
SHOWN = ("(()=>{const R=window.JarvisSettingsRegistry,o=settingsEditionOptions();"
         "return {bare_hands:R.targetShown('bare_hands',R.page,o),lab:R.targetShown('barehands_lab',R.page,o),"
         "shortcuts:R.targetShown('shortcuts',R.page,o)}})()")
LANDED = ("({category:SET.category,section:SET.section,"
          "rail:[...document.querySelectorAll('#settingsCategories [data-settings-item],#settingsCategories button')]"
          ".map(b=>b.textContent.trim()).filter(Boolean),"
          "text:(document.getElementById('modalContent').textContent||'').includes('Piloter l')})")
#: L'entrée Bare Hands du premier niveau de Sélection, telle que la roue la peint.
ITEM = ("(b=>b?{disabled:b.getAttribute('aria-disabled'),popup:b.getAttribute('aria-haspopup'),"
        "note:(b.querySelector('.tw-note')||{}).textContent||'',"
        "label:b.getAttribute('aria-label')||b.textContent,title:b.title}:null)"
        "(document.querySelector('#toolWheel .tw-item[data-tw-item=bare_hands]'))")
OPEN_SELECTION = [
    ["eval", "anchor", "document.querySelector('#toolWheel .tw-anchor').focus(),1", 100],
    ["key", "wheel", "Enter", 300],
    ["key", "down", "ArrowDown", 150],
    ["key", "selection", "Enter", 500],
]


def _page(tmp_path: Path, surface: str) -> Path:
    page = _served_page(tmp_path)
    html = page_edition_markup(page.read_text(encoding="utf-8"), {"JARVIS_PRODUCT_EDITION": "presentation"})
    page.write_text(barehands.page_surface_markup(html, surface), encoding="utf-8")
    return page


def _drive(tmp_path: Path, surface: str, plan: list) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    chrome = _chrome()
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    done = subprocess.run([node, str(HARNESS), str(_page(tmp_path, surface)), chrome, "@" + str(plan_file)],
                          capture_output=True, text=True, encoding="utf-8", timeout=560, check=False)
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout)[0]


def _shot(name: str, wait: int = 250) -> list:
    if not SHOTS:
        return []
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    return [["shot", "shot_" + name, str(Path(SHOTS) / f"{name}.png"), wait]]


def _no_errors(step: dict, *expected: str) -> None:
    """`/api/barehands` n'est pas doublé : la section le relit et le dit (« not stubbed »). `expected` : les refus
    attendus, journalisés en erreur par leur porte (Error Logs). Aucune autre erreur, aucune exception."""

    bad = [line for line in step["console"] if line["type"] == "exception"
           or (line["type"] == "error" and "not stubbed" not in line["text"]
               and not any(key in line["text"] for key in expected))]
    assert bad == [], bad


def _seed(tmp_path: Path) -> dict:
    return {"edition": PRESENTATION, "settings": _settings(tmp_path)}


def _settings_plan(name: str) -> list:
    return [
        ["eval", "offer", "JarvisBarehands.offer()", 50],
        ["eval", "hub", "openSettingsHub({source:'test'}),1", 500],
        ["eval", "cards", CARDS, 50],
        *_shot(f"{name}-settings-hub"),
        ["eval", "closeHub", "closeSettingsHub(),1", 400],
        ["eval", "shown", SHOWN, 50],
        ["eval", "open", "openSettingsTab('bare_hands'),1", 900],
        ["eval", "landed", LANDED, 50],
        *_shot(f"{name}-settings-bare-hands"),
        ["eval", "close", "closeSettings(),1", 400],
        *OPEN_SELECTION,
        ["eval", "item", ITEM, 50],
        *_shot(f"{name}-selection"),
    ]


@pytest.mark.parametrize("width, height", [(1440, 900), (390, 844)])
def test_assistant_mode_with_models_makes_bare_hands_a_product_gesture(tmp_path, width, height):
    step = _drive(tmp_path, "product", [{"width": width, "height": height, "seed": _seed(tmp_path),
                                         "actions": _settings_plan(f"product-{width}x{height}")}])
    _no_errors(step)
    r = step["results"]
    assert r["offer"] == {"surface": "product", "code": None, "note": "", "reason": ""}
    assert ["interface_interactions", "Raccourcis et Bare Hands"] in r["cards"]
    assert r["shown"] == {"bare_hands": True, "lab": False, "shortcuts": True}, "lab and diagnostics stay developer"
    assert r["landed"]["category"] == "interface_interactions" and r["landed"]["section"] == "bare_hands"
    assert r["landed"]["text"] is True, "the ordinary section (sensitivity, sleep, calibration) is drawn"
    assert r["item"] is not None and r["item"]["disabled"] is None and r["item"]["popup"] == "menu", r["item"]


def test_local_mode_is_unchanged_in_the_presentation_edition(tmp_path):
    step = _drive(tmp_path, "developer", [{"width": 1440, "height": 900, "seed": _seed(tmp_path),
                                           "actions": _settings_plan("local-1440x900")}])
    _no_errors(step)
    r = step["results"]
    assert r["offer"]["surface"] == "developer"
    assert ["interface_interactions", "Raccourcis clavier"] in r["cards"]
    assert r["shown"] == {"bare_hands": False, "lab": False, "shortcuts": True}
    assert r["landed"]["section"] != "bare_hands", "a hidden target never opens"
    assert r["item"] is not None and r["item"]["disabled"] is None, "Sélection › Bare Hands is as before"


def test_assistant_mode_without_models_says_why_instead_of_a_dead_control(tmp_path):
    actions = [
        ["eval", "spy", "(()=>{window.__gum=0;const md=navigator.mediaDevices;if(md){const real=md.getUserMedia.bind(md);"
                        "md.getUserMedia=c=>{window.__gum+=1;return real(c)}}return 1})()", 50],
        *_settings_plan("unavailable-1440x900"),
        ["key", "escape", "Escape", 300],
        ["eval", "pick", "JarvisInputArbitration.selectMethod('bare_hands')", 600],
        ["eval", "after", "({lifecycle:JarvisBarehands.lifecycleStatus().lifecycle,starting:JarvisBarehands.lifecycleStatus().starting,"
                          "gum:window.__gum,failure:JarvisBarehandsHudControl.failure(),"
                          "toasts:[...document.querySelectorAll('#toasts .toast')].map(t=>t.textContent)})", 50],
        *_shot("unavailable-1440x900-refused"),
    ]
    step = _drive(tmp_path, "unavailable", [{"width": 1440, "height": 900, "seed": _seed(tmp_path),
                                             "actions": actions}])
    # Le refus est un échec que la personne a vu : il part aussi dans Error Logs, sous ses deux portes.
    _no_errors(step, "barehands.hud_mode_refused", "selection.method_refused")
    r = step["results"]
    assert r["offer"]["surface"] == "unavailable" and r["offer"]["code"] == "barehands_assets_missing"
    assert ["interface_interactions", "Raccourcis clavier"] in r["cards"], "nothing to set: the card is unchanged"
    assert r["shown"]["bare_hands"] is False
    item = r["item"]
    assert item["disabled"] == "true" and item["note"] == "modèles absents"
    assert item["popup"] is None, "no chevron promising a second level that would not open"
    assert REASON in item["label"] and REASON in item["title"]
    after = r["after"]
    assert r["pick"] is None
    assert after["lifecycle"] == "off" and after["starting"] is False and after["gum"] == 0, "the camera is never asked"
    assert after["failure"] == f"Le mode « Actif » n’a pas été pris : {REASON}"
    assert any("Bare Hands : pas pris" in text and REASON in text for text in after["toasts"]), after["toasts"]
