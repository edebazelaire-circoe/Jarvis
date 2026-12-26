"""Voix de Maestro (GPT-Live) et composition du mode assistant, dans un vrai Chrome sans tête (Slice 04 de
maestro-duplex-live11-custom-voices ; contrat `docs/voice-profiles.md` §§ 7 et 10, `docs/symphonia-assistant-mode.md` § 5 bis).

Un VRAI Control Center isolé (runtime temporaire, port libre, jamais le JARVIS vivant) sert la page ; ses routes
`/api/voices` et `/api/settings` écrivent le fichier de réglages de ce runtime. Le fournisseur est simulé : un créateur
de voix factice (`FakeCreator`, qui refuse les noms commençant par « Refus » comme OpenAI refuserait un projet ZDR) et
le fil GPT-Live en mémoire de `test_voice_profile_routes.py` pour l'écoute. Une clé factice d'environnement seulement.

Ce que ce fichier prouve, par de vrais clics et de vraies frappes :

- la voix choisie, les voix originales (nom, description entière) et les voix intégrées ; rien ne déborde à 390 px ;
- créer : la garde locale (nom vide) n'envoie rien ; pendant la création, le bouton est figé, l'attente se dit et se
  compte, un second clic n'envoie rien ; la voix créée n'est PAS choisie, le focus va à « Utiliser cette voix » ;
  la même demande rend « existait déjà » sans nouvel appel ; un refus d'OpenAI montre son statut et son message ;
- choisir : `POST /api/settings {"live_voice"}`, le fichier suit, la page le relit et le dit ;
- écouter : « Maestro parle » se dit (409), puis l'extrait WAV se lit dans la page avec sa durée ;
- retirer : confirmation sur place (Annuler rend le focus), retrait local, refus 409 pour la voix choisie ;
- mode assistant : la composition est en tête du bloc « Voix de Maestro » (et la même dans Avancé) ; la valeur
  enregistrée illisible se dit sans choix pressé ; Continu se choisit au clavier et s'enregistre tout de suite (seul
  `assistant_voice_composition` part, rien au brouillon du pied), le bloc dit alors pourquoi les voix originales sont
  inactives ; revenir à Duplex annonce « Bascule demandée » ; Simple et Front Brain restent verrouillés ;
- jamais la clé dans le DOM ni dans les réponses de lecture.

Se saute si Chrome ou node manque. `JARVIS_BROWSER_SHOTS=<dossier>` garde les captures.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from aiohttp import web
import pytest

from tests import support_maestro_identity as fake_identity
from jarvis.adapters.openai_voices import CreatedVoice, VoiceCreationError
from jarvis.domain.symphonia_assistant import AssistantMode, AssistantModeConfig
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.control_center import ControlCenter
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings
from tests.unit.test_voice_profile_routes import FAST, PreviewWire
from tests.unit.test_wake_word_settings_browser import click, drive, eval_, got, key, type_in, wait

KEY = "sk-test-FAKE-voix-browser-4242"
CUSTOM = "voice_68e9c2b1a7f01"
OTHER = "voice_68e9c2b1a7f02"
DUPLEX = VoiceArchitectureSettings(DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))).to_dict()
SYMPHONIA = "https://symphonia.example.test"


class FakeCreator:
    """Créateur de voix simulé : lent (l'attente doit se voir), refuse les noms « Refus… » comme un 403 d'OpenAI."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, api_key: str) -> "FakeCreator":
        assert api_key == KEY
        return self

    async def create(self, name, description, script_hint=None):
        self.calls.append((name, description, script_hint))
        await asyncio.sleep(1.2)
        if name.startswith("Refus"):
            raise VoiceCreationError("voice_provider_forbidden", "OpenAI refuse la création pour ce projet.", status=502,
                                     provider_status=403, provider_message="Custom voices are not available with zero data retention.")
        return CreatedVoice(f"voice_new{len(self.calls):04d}", name, 1765300000, None)


class Served:
    def __init__(self, url: str, control: ControlCenter, creator: FakeCreator) -> None:
        self.url, self.control, self.creator = url, control, creator

    def stored(self) -> dict:
        return json.loads(self.control.settings_path.read_text(encoding="utf-8"))


async def _serve(tmp_path: Path, settings_patch: dict, assistant: AssistantModeConfig | None = None):
    control = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path,
                            **({"assistant": assistant} if assistant else {}))
    settings = control._settings()
    settings.update(settings_patch)
    control._write_settings(settings)
    creator = FakeCreator()
    routes = control.voice_profile_routes
    routes.creator_factory = creator
    routes.connector_factory = lambda api_key: (lambda: asyncio.sleep(0, result=PreviewWire()))
    routes.preview_options = FAST
    # La première écoute trouve Maestro en train de parler (409), les suivantes passent.
    answers = iter(["voice_speaking"])

    async def busy(_settings):
        return next(answers, None)

    routes._preview_busy = busy
    runner = web.AppRunner(control._app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, Served(f"http://127.0.0.1:{port}/", control, creator)


def _inventory() -> list[dict]:
    return [
        {"id": CUSTOM, "name": "Comédie animée", "prompt": vp.DEMO_VOICE_DESCRIPTION, "created_at": 1765200000, "provider": "openai"},
        {"id": OTHER, "name": "Narratrice calme", "prompt": "Voix féminine adulte originale, timbre clair, débit posé.",
         "created_at": 1765200100, "provider": "openai"},
    ]


@pytest.fixture
async def local(tmp_path, monkeypatch):
    for name in ("JARVIS_VOICE_ARCH", "JARVIS_ASSISTANT_MODE", "JARVIS_SYMPHONIA_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    runner, served = await _serve(tmp_path, {"voice_architecture": DUPLEX, vp.CUSTOM_VOICES_SETTING: _inventory(),
                                             vp.LIVE_VOICE_SETTING: CUSTOM})
    try:
        yield served
    finally:
        await runner.cleanup()


@pytest.fixture
async def assistant(tmp_path, monkeypatch):
    for name in ("JARVIS_VOICE_ARCH",):
        monkeypatch.delenv(name, raising=False)
    # Comme le lanceur : le mode est porté par l'environnement, que la composition lit (`resolve_voice_composition`).
    monkeypatch.setenv("JARVIS_ASSISTANT_MODE", "symphonia")
    monkeypatch.setenv("JARVIS_SYMPHONIA_URL", SYMPHONIA)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    runner, served = await _serve(tmp_path, {vp.CUSTOM_VOICES_SETTING: _inventory(), vp.LIVE_VOICE_SETTING: CUSTOM,
                                             "assistant_voice_composition": "turbo"},
                                  AssistantModeConfig(AssistantMode.SYMPHONIA, SYMPHONIA, "env"))
    # Symphonia (faux) détient l'identité ; les valeurs locales ci-dessus sont reprises à la première lecture.
    served.symphonia = fake_identity.FakeSymphoniaConnection()
    fake_identity.plug_core(served.control, served.control.runtime_root, served.symphonia)
    try:
        yield served
    finally:
        await runner.cleanup()


def _shots(tmp_path: Path) -> Path:
    target = Path(os.environ.get("JARVIS_BROWSER_SHOTS") or tmp_path)
    target.mkdir(parents=True, exist_ok=True)
    return target


OPEN_VOICES = [wait("!!document.getElementById('openSettings')"), eval_("(openSettingsTab('voice_output'),0)"),
               wait("!!document.querySelector('#voiceProfiles .vp-current')", 10000)]
STATE = """(()=>{const a=document.activeElement;return {status:document.getElementById('voiceProfilesStatus').textContent.replace(/\\s+/g,' ').trim(),
  error:document.getElementById('voiceProfilesError').innerText.replace(/\\s+/g,' ').trim(),
  focus:a?(a.id||[...a.attributes].filter(x=>x.name.startsWith('data-vp')).map(x=>x.name+'='+x.value).join(' ')||a.tagName):null}})()"""
STATUS = "document.getElementById('voiceProfilesStatus').textContent"
ERROR = "document.getElementById('voiceProfilesError').textContent"
#: L'état du contrôle de composition monté dans `slot` (bloc voix ou Avancé).
COMPOSITION = """(slot=>{const h=document.querySelector(slot);if(!h)return null;
  return {pressed:[...h.querySelectorAll('[data-composition-choice][aria-pressed=true]')].map(b=>b.dataset.compositionChoice),
    labels:[...h.querySelectorAll('[data-composition-choice]')].map(b=>b.textContent),
    desc:(h.querySelector('.vc-desc')||{}).textContent||null,problem:(h.querySelector('[data-composition-problem]')||{}).innerText||null,
    status:(h.querySelector('[data-composition-status]')||{}).textContent||'',
    restart:(h.querySelector('[data-composition-restart]')||{}).textContent||null,
    focus:document.activeElement&&document.activeElement.dataset?document.activeElement.dataset.compositionChoice||null:null}})(%s)"""
VOICE_SLOT = "[data-vp-composition-slot]"
ARCH_SLOT = "[data-assistant-composition-slot]"


def composition(slot: str) -> str:
    return COMPOSITION % json.dumps(slot)


LEAK = f"document.documentElement.outerHTML.includes({json.dumps(KEY)})"


def posts(out: dict, path: str, method: str = "POST") -> list:
    return [r for r in out["requests"] if r["path"] == path and r["method"] == method]


async def test_list_create_select_listen_and_remove_against_the_real_routes(local, tmp_path):
    shots = _shots(tmp_path)
    out = await drive(local.url, [{"width": 1440, "height": 900, "actions": [
        *OPEN_VOICES,
        eval_("""(()=>({rows:[...document.querySelectorAll('[data-vp-voice]')].map(e=>e.dataset.vpVoice),
          chosen:document.querySelector('.vp-voice[aria-current=true]').dataset.vpVoice,
          builtinOpen:document.querySelector('[data-vp-builtin]').open,
          composition:document.querySelector('[data-vp-composition-slot]').childElementCount,
          current:document.querySelector('.vp-current').innerText.replace(/\\s+/g,' ')}))()""", "initial"),
        # --- créer : garde locale, attente visible, double clic sans effet, voix NON choisie
        click("[data-vp-create-open]"), wait("document.activeElement&&document.activeElement.id==='vp_name'"),
        click("[data-vp-create]"), eval_(STATE, "local_guard"),
        eval_("document.getElementById('vp_name').getAttribute('aria-invalid')", "name_invalid"),
        type_in("#vp_name", "Conteur grave"),
        click("[data-vp-example]"), eval_("document.getElementById('vp_description').value", "example"),
        click("[data-vp-create]"),
        wait("document.querySelector('[data-vp-create]').disabled&&!!document.querySelector('[data-vp-elapsed]')"),
        eval_(STATE, "pending"), click("[data-vp-create]"),
        wait("/créée et ajoutée/.test(" + STATUS + ")", 10000), eval_(STATE, "created"),
        eval_(f"!!document.querySelector('[data-vp-voice=voice_new0001]')&&document.querySelector('.vp-voice[aria-current=true]').dataset.vpVoice", "still_chosen"),
        # --- la même demande : « existait déjà », aucun nouvel appel
        click("[data-vp-create-open]"), type_in("#vp_name", "Conteur grave"), click("[data-vp-example]"),
        click("[data-vp-create]"), wait("/existait déjà/.test(" + STATUS + ")", 10000), eval_(STATE, "reused"),
        # --- un refus d'OpenAI : statut et message du fournisseur
        click("[data-vp-create-open]"), type_in("#vp_name", "Refus ZDR"), click("[data-vp-example]"),
        click("[data-vp-create]"), wait(ERROR + ".length>0", 10000), eval_(STATE, "refused"),
        eval_("!!document.getElementById('vpCreate')&&document.getElementById('vp_name').value", "kept_input"),
        {"a": "shot", "path": str(shots / "create-refused.png")},
        click("[data-vp-create-close]"),
        # --- choisir une autre voix
        click(f"[data-vp-use='{OTHER}']"), wait("/choisie/.test(" + STATUS + ")", 10000), eval_(STATE, "selected"),
        eval_("document.querySelector('.vp-voice[aria-current=true]').dataset.vpVoice", "chosen_after"),
        # --- écouter : Maestro parle d'abord (409), puis l'extrait se lit dans la page
        click(f"[data-vp-listen='{CUSTOM}']"), wait(ERROR + ".length>0", 10000), eval_(STATE, "busy"),
        click(f"[data-vp-listen='{CUSTOM}']"), wait("!!document.querySelector('[data-vp-audio] audio')", 15000),
        eval_("""(()=>{const a=document.querySelector('[data-vp-audio] audio');return {src:a.src.slice(0,5),
          row:a.closest('[data-vp-voice]').dataset.vpVoice,facts:document.querySelector('[data-vp-audio]').innerText.replace(/\\s+/g,' ')}})()""", "audio"),
        eval_(STATE, "listened"),
        # --- retirer : confirmation, annuler, retirer ; la voix choisie est refusée (409)
        click(f"[data-vp-remove='{CUSTOM}']"), eval_("document.querySelector('.vp-confirm').innerText.replace(/\\s+/g,' ')", "confirm"),
        click("[data-vp-remove-cancel]"), eval_(STATE, "cancelled"),
        click(f"[data-vp-remove='{CUSTOM}']"), click(f"[data-vp-remove-confirm='{CUSTOM}']"),
        wait(f"!document.querySelector('[data-vp-voice={CUSTOM}]')", 10000), eval_(STATE, "removed"),
        click(f"[data-vp-remove='{OTHER}']"), click(f"[data-vp-remove-confirm='{OTHER}']"),
        wait(ERROR + ".length>0", 10000), eval_(STATE, "remove_selected"),
        eval_(LEAK, "leak"),
    ]}, {"width": 390, "height": 844, "actions": [
        *OPEN_VOICES, click("[data-vp-create-open]"),
        eval_("""(()=>{const h=document.getElementById('voiceProfiles');return {wide:[...h.querySelectorAll('*')].filter(e=>e.getBoundingClientRect().right>innerWidth+1).length,
          over:h.scrollWidth>h.clientWidth+1}})()""", "narrow"),
        {"a": "shot", "path": str(shots / "narrow.png")},
    ]}])
    step = out["steps"][0]
    initial = got(step, "initial")
    assert initial["rows"][:2] == [CUSTOM, OTHER] and initial["chosen"] == CUSTOM and initial["builtinOpen"] is False
    assert initial["composition"] == 0  # mode local : la composition du mode assistant n'apparaît pas
    assert "Voix choisie Comédie animée" in initial["current"] and "Voix en service" in initial["current"]

    assert got(step, "local_guard")["focus"] == "vp_name" and got(step, "name_invalid") == "true"
    assert got(step, "example") == vp.DEMO_VOICE_DESCRIPTION
    pending = got(step, "pending")
    assert "Création de « Conteur grave » chez OpenAI en cours" in pending["status"]
    created = got(step, "created")
    assert "pas encore utilisée" in created["status"] and created["focus"] == "data-vp-use=voice_new0001"
    assert got(step, "still_chosen") == CUSTOM
    # Un seul appel pour la création + le double clic + la même demande ; puis le refus : deux appels en tout.
    assert [call[0] for call in local.creator.calls] == ["Conteur grave", "Refus ZDR"]
    assert len(posts(out, "/api/voices")) == 3  # créer, même demande (réutilisée), refus ; jamais le second clic
    assert "existait déjà" in got(step, "reused")["status"]
    refused = got(step, "refused")
    assert "OpenAI refuse la création pour ce projet." in refused["error"]
    assert "Statut OpenAI HTTP 403" in refused["error"] and "zero data retention" in refused["error"]
    assert got(step, "kept_input") == "Refus ZDR"

    assert "Narratrice calme" in got(step, "selected")["status"] and got(step, "chosen_after") == OTHER
    assert json.loads(posts(out, "/api/settings")[0]["body"]) == {"live_voice": OTHER}

    busy = got(step, "busy")
    assert "Maestro parle." in busy["error"] and "veille" in busy["error"] and busy["focus"] == f"data-vp-listen={CUSTOM}"
    audio = got(step, "audio")
    assert audio["src"] == "blob:" and audio["row"] == CUSTOM and "Durée de l’extrait" in audio["facts"]
    assert "minute active" in audio["facts"]

    assert "existe toujours chez OpenAI" in got(step, "confirm") and "limite de 100" in got(step, "confirm")
    assert got(step, "cancelled")["focus"] == f"data-vp-remove={CUSTOM}"
    assert "OpenAI ne permet pas de supprimer" in got(step, "removed")["status"]
    assert "voix Live choisie" in got(step, "remove_selected")["error"]
    assert "Code voice_profile_selected" in got(step, "remove_selected")["error"]
    assert got(step, "leak") is False

    stored = local.stored()
    assert stored[vp.LIVE_VOICE_SETTING] == OTHER
    assert [item["id"] for item in stored[vp.CUSTOM_VOICES_SETTING]] == [OTHER, "voice_new0001"]
    assert KEY not in local.control.settings_path.read_text(encoding="utf-8")

    narrow = got(out["steps"][1], "narrow")
    assert narrow == {"wide": 0, "over": False}
    assert out["console"] == [], out["console"]


async def test_assistant_mode_composition_in_the_voice_block_and_in_advanced_saves_at_once(assistant, tmp_path):
    shots = _shots(tmp_path)
    saved = f"/enregistrée/.test(document.querySelector('{VOICE_SLOT} [data-composition-status]').textContent)"
    out = await drive(assistant.url, [{"width": 1440, "height": 900, "actions": [
        *OPEN_VOICES, wait(f"!!document.querySelector('{VOICE_SLOT} .vc-seg')"),
        eval_(composition(VOICE_SLOT), "initial"),
        eval_(f"document.querySelector('{VOICE_SLOT}').compareDocumentPosition(document.querySelector('.vp-current'))&4", "on_top"),
        {"a": "shot", "path": str(shots / "voice-block-problem.png")},
        # Au clavier : le bouton « Continu » reçoit le focus, Entrée l'enregistre tout de suite (sans le pied).
        eval_(f"document.querySelector('{VOICE_SLOT} [data-composition-choice=continuous_brain]').focus()"), key("Enter"),
        wait(saved, 10000), wait("!!document.querySelector('[data-vp-unusable]')", 10000),
        eval_(composition(VOICE_SLOT), "continu"), eval_("(document.querySelector('[data-vp-unusable]')||{}).textContent", "unusable"),
        eval_("SET.dirty", "dirty"),
        # Depuis le retour arrière, revenir à Duplex demande une bascule ; les voix originales redeviennent actives.
        click(f"{VOICE_SLOT} [data-composition-choice=duplex]"),
        wait(f"/Bascule demandée/.test((document.querySelector('{VOICE_SLOT} [data-composition-restart]')||{{}}).textContent||'')", 10000),
        wait("!document.querySelector('[data-vp-unusable]')", 10000),
        eval_(composition(VOICE_SLOT), "duplex"),
        {"a": "shot", "path": str(shots / "voice-block-switch.png")},
        # Le même contrôle dans Avancé › Architecture & compatibilité : même valeur, même enregistrement immédiat.
        eval_("(openSettingsTab('architecture_compat'),0)"), wait(f"!!document.querySelector('{ARCH_SLOT} .vc-seg')", 10000),
        eval_(composition(ARCH_SLOT), "advanced"),
        eval_("document.querySelector('fieldset.assistant-locked').disabled", "locked"),
        click(f"{ARCH_SLOT} [data-composition-choice=continuous_brain]"),
        wait(f"/enregistrée/.test(document.querySelector('{ARCH_SLOT} [data-composition-status]').textContent)", 10000),
        eval_(composition(ARCH_SLOT), "advanced_saved"),
        eval_(LEAK, "leak"),
    ]}, {"width": 390, "height": 844, "actions": [
        *OPEN_VOICES, wait(f"!!document.querySelector('{VOICE_SLOT} .vc-seg')"),
        eval_(f"""(()=>{{const h=document.querySelector('{VOICE_SLOT}');return {{wide:[...h.querySelectorAll('*')].filter(e=>e.getBoundingClientRect().right>innerWidth+1).length}}}})()""", "narrow"),
    ]}])
    step = out["steps"][0]
    initial = got(step, "initial")
    assert initial["pressed"] == [] and "Composition enregistrée illisible" in initial["problem"] and "turbo" in initial["problem"]
    assert initial["labels"] == ["Duplex GPT-Live (par défaut)", "Continu (retour arrière)"] and initial["desc"] is None
    assert got(step, "on_top") == 4  # avant la voix choisie : en tête du bloc
    continu = got(step, "continu")
    assert continu["pressed"] == ["continuous_brain"] and continu["focus"] == "continuous_brain" and continu["problem"] is None
    assert "ne répond jamais seule" in continu["desc"] and "« Continu (retour arrière) » enregistrée" in continu["status"]
    # Depuis une valeur illisible la Voix ne démarrait pas : aucune bascule à annoncer (`plan_voice_switch`).
    assert continu["restart"] is None and "prochain démarrage" in continu["status"]
    assert "Voix originales inactives" in got(step, "unusable")
    assert got(step, "dirty") is False  # rien au brouillon du pied
    duplex = got(step, "duplex")
    assert duplex["pressed"] == ["duplex"] and "Bascule demandée" in duplex["restart"] and "gpt-live-1.1" in duplex["desc"]
    advanced = got(step, "advanced")
    assert advanced["pressed"] == ["duplex"] and advanced["labels"] == initial["labels"] and "Bascule demandée" in advanced["restart"]
    assert got(step, "locked") is True
    assert got(step, "advanced_saved")["pressed"] == ["continuous_brain"]
    assert assistant.stored()["assistant_voice_composition"] == "continuous_brain"
    # Chaque choix envoie ce seul champ, tout de suite ; jamais l'architecture locale.
    sent = [json.loads(r["body"]) for r in posts(out, "/api/settings")]
    assert sent == [{"assistant_voice_composition": "continuous_brain"}, {"assistant_voice_composition": "duplex"},
                    {"assistant_voice_composition": "continuous_brain"}]
    assert got(step, "leak") is False
    assert got(out["steps"][1], "narrow") == {"wide": 0}
    assert out["console"] == [], out["console"]


async def test_assistant_mode_selection_is_kept_by_symphonia_and_an_unreachable_one_is_shown(assistant, tmp_path):
    from jarvis.adapters.symphonia_brain import SymphoniaCallError

    shots = _shots(tmp_path)
    settings = assistant.control._settings()
    settings["assistant_voice_composition"] = "duplex"
    assistant.control._write_settings(settings)
    out = await drive(assistant.url, [{"width": 1440, "height": 900, "actions": [
        *OPEN_VOICES,
        click(f"[data-vp-use='{OTHER}']"), wait("/séance vocale/.test(" + STATUS + ")", 10000), eval_(STATE, "selected"),
        {"a": "shot", "path": str(shots / "assistant-voices-desktop.png")},
    ]}, {"width": 390, "height": 844, "actions": [
        *OPEN_VOICES, {"a": "shot", "path": str(shots / "assistant-voices-mobile.png")},
    ]}])
    assert "séance vocale" in got(out["steps"][0], "selected")["status"]
    assert assistant.symphonia.state["live_voice"] == OTHER
    assert [item["id"] for item in assistant.symphonia.state["custom_voices"]] == [CUSTOM, OTHER]
    assert not {vp.LIVE_VOICE_SETTING, vp.CUSTOM_VOICES_SETTING} & set(assistant.stored())
    assert out["console"] == [], out["console"]

    assistant.symphonia.failures[("GET", "/api/maestro/identity")] = SymphoniaCallError(
        "identity_read", "symphonia_transport_failed", reaction=None, reason=None, transport=True)
    failed = await drive(assistant.url, [{"width": width, "height": height, "actions": [
        wait("!!document.getElementById('openSettings')"), eval_("(openSettingsTab('voice_output'),0)"),
        wait("/injoignable/.test((document.getElementById('voiceProfilesError')||{}).textContent||'')", 10000),
        eval_("document.getElementById('voiceProfiles').innerText", "text"),
        {"a": "shot", "path": str(shots / f"assistant-voices-unreachable-{width}.png")},
    ]} for width, height in ((1440, 900), (390, 844))])
    for step in failed["steps"]:
        text = got(step, "text")
        assert "Symphonia est injoignable" in text and "Relire l’état" in text and "Comédie animée" not in text
