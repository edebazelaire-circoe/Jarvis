"""Voix de Maestro (GPT-Live) : le rendu pur du module servi, exécuté par node sur la VRAIE charge de `GET /api/voices`.

Slice 04 de maestro-duplex-live11-custom-voices (`docs/voice-profiles.md` §§ 7 et 10). L'état vient des routes de la
Slice 03 (`VoiceProfileRoutes.payload`), jamais d'une liste écrite ici. Ce que ce fichier prouve, sans navigateur :

- voix intégrées et voix originales (nom + description), la voix choisie marquée, les voix originales dites
  synthétiques ; la vérité de Voice (`runtime`) : refus d'OpenAI et voix précédente, choix pas encore repris ;
- voix originales inutilisables sous la composition continue, avec la raison du serveur ;
- anciens réglages (ni inventaire ni `live_voice`) : la voix partagée, les voix intégrées ouvertes, aucune erreur ;
- la création : bornes servies, exemple proposé mais jamais pré-rempli, règle d'usage et faits de coût ;
- chaque famille d'erreur rend le message du serveur, le statut et le message d'OpenAI, un fait par ligne ;
- jamais de clé dans la charge ni dans la page, jamais de texte tronqué.

Le comportement (requêtes, attentes, focus, lecture audio) est prouvé dans Chrome : `test_voice_profiles_settings_browser.py`.
"""

from __future__ import annotations

from html import unescape
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

import pytest

from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.control_center import ControlCenter
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "jarvis" / "runtime" / "control_center_voice_profiles.js"
PAGE = ROOT / "jarvis" / "runtime" / "control_center.html"
KEY = "sk-test-FAKE-voix-0123456789"
CUSTOM = "voice_68e9c2b1a7f01"
OTHER = "voice_68e9c2b1a7f02"
DUPLEX = VoiceArchitectureSettings(DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))).to_dict()


def node_eval(tmp_path: Path, expression: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / "eval.cjs"
    script.write_text(f"const M=require({json.dumps(str(MODULE))});process.stdout.write(JSON.stringify({expression}));",
                      encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def render(tmp_path: Path, state: dict, view: dict | None = None) -> str:
    return node_eval(tmp_path, f"M.html({json.dumps(state)},{json.dumps(view or {})})")


def text_of(markup: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("JARVIS_VOICE_ARCH", "JARVIS_ASSISTANT_MODE", "JARVIS_SYMPHONIA_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    center = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path)
    settings = center._settings()
    settings["voice_architecture"] = DUPLEX
    vp.add_profile(settings, vp.VoiceProfile(CUSTOM, "Comédie <animée>", vp.DEMO_VOICE_DESCRIPTION, 1765200000))
    vp.add_profile(settings, vp.VoiceProfile(OTHER, "Narratrice calme", "Voix féminine adulte originale, posée.", 1765200100))
    vp.select_live_voice(settings, CUSTOM)
    center._write_settings(settings)
    return center


def payload(control: ControlCenter) -> dict:
    return control.voice_profile_routes.payload(control._settings())


def rows(html: str) -> dict[str, str]:
    parts = re.split(r'(?=<li class="vp-voice)', html)
    return {re.search(r'data-vp-voice="([^"]+)"', p).group(1): p for p in parts if p.startswith('<li class="vp-voice')}


def test_builtin_and_original_voices_render_with_the_selected_one_marked(tmp_path, control):
    state = payload(control)
    html = render(tmp_path, state)
    voices = rows(html)
    assert list(voices) == [CUSTOM, OTHER, *vp.LIVE_BUILTIN_VOICES]
    chosen = voices[CUSTOM]
    assert 'aria-current="true"' in chosen and "Voix choisie" in chosen and "data-vp-use" not in chosen
    # Nom échappé, description entière (jamais coupée), marquée synthétique.
    assert "Comédie &lt;animée&gt;" in chosen and "<animée>" not in html
    assert vp.DEMO_VOICE_DESCRIPTION.replace("'", "&#39;") in chosen and "Synthétique" in chosen
    assert f'data-vp-use="{OTHER}"' in voices[OTHER] and 'aria-label="Utiliser la voix Narratrice calme"' in voices[OTHER]
    # Une voix intégrée n'est ni synthétique « originale » ni retirable ; elle s'écoute et se choisit.
    marin = voices["marin"]
    assert "Synthétique" not in marin and "data-vp-remove" not in marin
    assert 'data-vp-listen="marin"' in marin and 'data-vp-use="marin"' in marin
    current = text_of(html.split('<dl class="vp-current">')[1].split("</dl>")[0])
    assert "Voix choisie Comédie <animée>" in current and "Votre choix pour GPT-Live" in current
    assert "Pas encore connue" in current  # aucune publication de Voice : dit, jamais inventé
    # Voix originales en premier, voix intégrées derrière une divulgation fermée.
    assert re.search(r'<details class="vp-group vp-builtin" data-vp-builtin>', html)
    assert "2 sur 100 pour l’organisation" in html


def test_runtime_refusal_names_the_refused_voice_and_the_one_still_speaking(tmp_path, control):
    choice = vp.resolve_live_voice(control._settings(), "cedar")
    vp.write_live_voice_status(control.runtime_root, choice, effective=vp.LiveVoice(OTHER, "custom", "previous", "Narratrice calme"),
                               refused={"voice": CUSTOM, "kind": "provider_error", "code": "voice_provider_failed", "at": time.time()})
    html = render(tmp_path, payload(control))
    refused = text_of(html.split("data-vp-refused>")[1].split("</div></div>")[0])
    assert "OpenAI a refusé la voix « Comédie <animée> »" in refused
    assert "Maestro parle avec la voix précédente, « Narratrice calme »" in refused
    assert "voice_provider_failed" in refused
    assert "Voix en service Narratrice calme" in text_of(html)


def test_a_selection_not_yet_taken_by_voice_says_it_applies_at_the_next_start(tmp_path, control):
    settings = control._settings()
    vp.write_live_voice_status(control.runtime_root, vp.resolve_live_voice(settings, "cedar"),
                               effective=vp.LiveVoice(CUSTOM, "custom", "live_voice", "Comédie"))
    vp.select_live_voice(settings, OTHER)
    control._write_settings(settings)
    state = payload(control)
    assert state["runtime"]["matches_settings"] is False
    html = render(tmp_path, state)
    assert "data-vp-pending-apply" in html and "s’appliquera au prochain démarrage de la voix" in html
    assert "data-vp-refused" not in html


def test_custom_voices_under_the_continuous_rollback_say_why_they_are_inactive(tmp_path, control):
    settings = control._settings()
    settings.pop("voice_architecture")
    settings["voice_arch"] = "continuous_brain"
    control._write_settings(settings)
    state = payload(control)
    html = render(tmp_path, state)
    note = text_of(html.split("data-vp-unusable>")[1].split("</div>")[0])
    assert "Voix originales inactives" in note and state["composition"]["reason"].replace("'", "'") in note


def test_old_settings_without_inventory_or_live_voice_render_the_shared_voice(tmp_path, monkeypatch):
    for name in ("JARVIS_VOICE_ARCH", "JARVIS_ASSISTANT_MODE", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    center = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path)
    stored = center._settings()
    stored.pop(vp.CUSTOM_VOICES_SETTING, None)
    stored.pop(vp.LIVE_VOICE_SETTING, None)
    center._write_settings(stored)
    state = payload(center)
    html = render(tmp_path, state)
    assert "Aucune voix originale pour l’instant." in html
    # Rien d'autre à montrer : les voix intégrées sont ouvertes, la voix partagée est dite comme telle.
    assert re.search(r'data-vp-builtin open>', html)
    assert "Voix partagée « Cedar » (aucun choix GPT-Live enregistré)" in text_of(html)
    # La voix partagée n'est pas un choix explicite : dite comme telle, et choisissable pour écrire une valeur explicite.
    cedar = rows(html)["cedar"]
    assert 'aria-current="true"' not in html and "Voix partagée, en service par défaut" in cedar
    assert 'data-vp-use="cedar"' in cedar
    assert "data-vp-problem" not in html


def test_an_unknown_stored_selection_is_said_with_the_shared_voice_taking_over(tmp_path, control):
    settings = control._settings()
    settings[vp.LIVE_VOICE_SETTING] = "voice_gone0000"
    control._write_settings(settings)
    html = render(tmp_path, payload(control))
    assert "data-vp-problem" in html and "n’est plus dans la liste" in html


def test_creation_panel_uses_served_bounds_offers_the_example_without_prefilling_it(tmp_path, control):
    state = payload(control)
    html = render(tmp_path, state, {"createOpen": True})
    create = html.split('<section class="vp-create"')[1]
    lim = state["limits"]
    assert f'id="vp_name" name="name" maxlength="{lim["name_max_chars"]}"' in create
    assert f'maxlength="{lim["description_max_chars"]}"' in create and f'maxlength="{lim["script_hint_max_chars"]}"' in create
    # L'exemple est proposé (bouton), jamais la valeur ; le texte d'essai est derrière une divulgation fermée.
    assert "Partir de l’exemple « Comédie animée »" in create
    description = re.search(r'<textarea id="vp_description"[^>]*>(.*?)</textarea>', create, re.S).group(1)
    assert description == ""
    assert re.search(r'<details class="vp-hint-text" data-vp-script>', create)
    facts = text_of(create)
    assert "imitation d'une personne réelle" in facts and "synthétique" in facts
    for fact in ("Création Gratuite", "Écoute Facturée à la minute active de GPT-Live",
                 "Zero Data Retention Création incompatible", "Limite 100 voix par organisation OpenAI",
                 "Suppression chez OpenAI Impossible"):
        assert fact in facts, fact
    # Le bouton « Créer une voix originale » laisse place au panneau ouvert.
    assert "data-vp-create-open" not in html


def test_create_button_is_disabled_while_any_creation_is_pending(tmp_path, control):
    state = payload(control)
    assert 'data-vp-create disabled' in render(tmp_path, state, {"createOpen": True, "busy": "create"})
    other_window = {**state, "creation": {**state["creation"], "in_progress": True}}
    pending = render(tmp_path, other_window, {"createOpen": True})
    assert 'data-vp-create disabled' in pending and "Une création est déjà en cours (autre fenêtre)" in pending
    # Une action en vol fige toute la liste : une seule action à la fois.
    busy = render(tmp_path, state, {"busy": "select", "target": OTHER})
    assert all(" disabled" in button for button in re.findall(r"<button[^>]*data-vp-(?:use|listen|remove)=[^>]*>", busy))


def test_missing_key_is_said_before_creating_with_a_way_to_connexions(tmp_path, control, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    state = payload(control)
    assert state["creation"]["api_key_set"] is False
    html = render(tmp_path, state, {"createOpen": True})
    assert "data-vp-key-missing" in html and "data-vp-open-keys" in html


@pytest.mark.parametrize("surfaces,page", [("visible", "Plugins & MCP"), ("hidden", "Connexions")])
def test_the_keys_link_names_the_page_of_the_edition_the_person_sees(tmp_path, surfaces, page):
    """Une clé manquante ou refusée envoie vers la page des clés sous le nom que l'édition montre (registre des
    Réglages, `categoryLabel`) : « Plugins & MCP » en édition complète, « Connexions » en édition produit."""
    registry = ROOT / "jarvis" / "runtime" / "control_center_settings_registry.js"
    expression = (f"(globalThis.settingsEditionOptions=()=>({{developerSurfaces:{json.dumps(surfaces)}}}),"
                  f"globalThis.JarvisSettingsRegistry=require({json.dumps(str(registry))}),M.keysPage())")
    assert node_eval(tmp_path, expression) == f"Réglages › {page} › Fournisseurs"


ERRORS = [
    ({"code": "voice_provider_key_missing", "message": "Aucune clé OpenAI sur ce poste : ajoutez-la dans Réglages › Connexions.",
      "status": 503}, ["Aucune clé OpenAI sur ce poste", "Code voice_provider_key_missing"], True),
    ({"code": "voice_provider_forbidden", "message": "OpenAI interdit cette création.", "provider_status": 403,
      "provider_message": "Zero data retention is enabled", "status": 502},
     ["OpenAI interdit cette création.", "Statut OpenAI HTTP 403", "Message d’OpenAI Zero data retention is enabled",
      "Zero Data Retention"], False),
    ({"code": "voice_provider_unauthorized", "message": "Clé refusée.", "provider_status": 401, "status": 502},
     ["Clé refusée.", "Statut OpenAI HTTP 401", "Réglages › Connexions"], True),
    ({"code": "voice_provider_rate_limited", "message": "Trop de demandes.", "provider_status": 429, "status": 429},
     ["Trop de demandes.", "Statut OpenAI HTTP 429", "100 voix"], False),
    ({"code": "voice_provider_invalid", "message": "OpenAI refuse la description.", "provider_status": 400,
      "provider_message": "prompt rejected", "status": 422}, ["Message d’OpenAI prompt rejected", "Reformulez"], False),
    ({"code": "voice_provider_timeout", "message": "", "status": 504}, ["OpenAI n’a pas répondu à temps."], False),
    ({"code": "voice_profile_not_saved", "message": "Voix créée mais non écrite.", "detail": "voice_abc123", "status": 500},
     ["Identifiant OpenAI voice_abc123"], False),
    ({"code": "voice_preview_busy", "message": "Maestro écoute ou parle en ce moment : mettez-le en veille, puis réessayez l'écoute.",
      "detail": "voice_speaking", "status": 409}, ["mettez-le en veille", "État Maestro parle."], False),
    ({"code": "voice_preview_refused", "message": "", "status": 502}, ["OpenAI a refusé d’ouvrir une séance avec cette voix."], False),
    ({"code": "voice_profile_selected", "message": "", "status": 409},
     ["C’est la voix choisie : choisissez-en une autre avant de la retirer."], False),
    ({"code": "live_voice_unknown", "message": "Cette voix n'est pas dans l'inventaire.", "status": 400},
     ["Cette voix n'est pas dans l'inventaire.", "Code live_voice_unknown"], False),
    ({"code": "page_timeout", "message": "Aucune réponse après 45 s.", "status": 0}, ["Aucune réponse après 45 s.", "Relire l’état"], False),
]


@pytest.mark.parametrize("error,expected,key_link", ERRORS, ids=[e[0]["code"] for e in ERRORS])
def test_every_error_family_shows_the_real_cause_one_fact_per_line(tmp_path, control, error, expected, key_link):
    html = render(tmp_path, payload(control), {"error": node_eval(tmp_path, f"M.describeError({json.dumps(error)},'create')")})
    region = html.split('id="voiceProfilesError" role="alert">')[1].split('</div>\n      <div class="vp-body">')[0]
    shown = text_of(region)
    for fragment in expected:
        assert fragment in shown, (fragment, shown)
    assert ("data-vp-open-keys" in region) is key_link
    # Un fait par élément : chaque ligne est son propre bloc, jamais une suite jointe par « · ».
    assert "·" not in region


def test_every_route_error_code_has_a_readable_fallback(tmp_path):
    """Chaque code des tableaux du contrat (§ 7) a une phrase de repli, pour le cas où le serveur n'envoie pas de texte."""
    messages = node_eval(tmp_path, "M.MESSAGES")
    section = (ROOT / "docs" / "voice-profiles.md").read_text(encoding="utf-8").split("## 7. API du Control Center")[1].split("## 8.")[0]
    busy_details = {"voice_listening", "voice_speaking", "voice_thinking", "voice_waiting",  # `detail`, pas un code
                    "live_voice_previous"}  # clé de réglage citée par le texte, pas un code
    codes = {code for code in re.findall(r"`((?:voice|live_voice)_[a-z_]+)`", section)} - busy_details
    codes |= {f"voice_{field}_{kind}" for field in ("name", "description") for kind in ("invalid", "too_short", "too_long")}
    codes |= {"voice_script_hint_invalid", "voice_script_hint_too_long"}
    assert {"voice_preview_busy", "voice_provider_key_missing", "voice_profile_selected"} <= codes
    assert sorted(codes - set(messages)) == []


def test_no_key_reaches_the_payload_or_the_page_and_no_text_is_truncated(tmp_path, control):
    state = payload(control)
    assert KEY not in json.dumps(state)
    html = render(tmp_path, state, {"createOpen": True})
    assert KEY not in html and "sk-" not in html
    module = MODULE.read_text(encoding="utf-8")
    page = PAGE.read_text(encoding="utf-8")
    styles = "\n".join(line for line in page.splitlines() if line.startswith((".vp", ".vc-")))
    assert styles, "styles du bloc Voix de Maestro absents"
    for forbidden in ("text-overflow", "line-clamp", "-webkit-box-orient"):
        assert forbidden not in module and forbidden not in styles
    assert "…" not in text_of(html)


# ------------------------------------------------- composition du mode assistant (un seul contrôle, deux endroits)


def composition_setting(stored: object) -> dict:
    from jarvis.runtime.assistant_containment import voice_composition_payload
    return voice_composition_payload({} if stored is None else {"assistant_voice_composition": stored})


def composition_html(tmp_path: Path, setting: dict, view: dict | None = None) -> str:
    return node_eval(tmp_path, f"M.compositionHtml({json.dumps(setting)},{json.dumps(view or {})})")


def test_composition_is_a_compact_two_option_control_built_from_the_server_choices(tmp_path):
    setting = composition_setting(None)
    html = composition_html(tmp_path, setting, {"idPrefix": "vpComposition"})
    buttons = re.findall(r'<button type="button" class="vc-opt" data-composition-choice="([^"]+)" aria-pressed="(true|false)">([^<]+)</button>', html)
    assert buttons == [(c["id"], "true" if c["id"] == setting["value"] else "false", c["label"]) for c in setting["choices"]]
    assert 'role="group" aria-label="Composition de la voix"' in html and "<legend>Composition de la voix</legend>" in html
    # Seule la phrase de l'option choisie est montrée, avec son modèle.
    duplex = setting["choices"][0]
    assert text_of(re.search(r'<p class="vc-desc"[^>]*>(.*?)</p>', html, re.S).group(1)) == f"{duplex['description']} {duplex['live_model']}"
    assert setting["choices"][1]["description"] not in unescape(html)
    assert "Enregistré dès que vous choisissez" in html and "Simple et Front Brain restent verrouillés" in html
    assert "data-composition-problem" not in html and "data-composition-restart" not in html


def test_composition_states_problem_pending_switch_and_error(tmp_path):
    invalid = composition_setting("turbo")
    problem = composition_html(tmp_path, invalid)
    assert 'aria-pressed="true"' not in problem and "vc-desc" not in problem
    assert "Composition enregistrée illisible" in problem and "turbo" in problem
    busy = composition_html(tmp_path, composition_setting(None), {"busy": "continuous_brain",
                                                                   "pending": "Enregistrement de « Continu (retour arrière) » en cours"})
    assert busy.count("disabled") == 2 and "data-composition-elapsed" in busy and "Enregistrement de" in busy
    switching = composition_html(tmp_path, composition_setting("continuous_brain"), {"switchPending": True})
    assert "Bascule demandée : la voix de Maestro redémarre" in switching
    failed = composition_html(tmp_path, composition_setting(None), {"error": node_eval(
        tmp_path, "M.describeError({code:'assistant_voice_composition_invalid',message:'Composition refusée.',status:400},'composition')")})
    region = failed.split("data-composition-error>")[1].split("</div>")[0]
    assert "Composition refusée." in region and "Code assistant_voice_composition_invalid" in text_of(failed)


def test_the_voice_block_has_a_composition_slot_above_the_current_voice(tmp_path, control):
    html = render(tmp_path, payload(control))
    assert html.index("data-vp-composition-slot") < html.index('<dl class="vp-current">')
