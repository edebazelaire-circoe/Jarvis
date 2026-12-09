"""Page du Control Center en mode assistant Symphonia (`docs/symphonia-assistant-mode.md` § 8, Slice 05).

Modèle pur exécuté par node, nourri des fixtures `assistant_status_*.json` :

- la puce : `degraded` rouge persistant « SYMPHONIA INACCESSIBLE · MODE DÉGRADÉ » avec la phrase de Core, la prochaine
  tentative (compte à rebours) et depuis quand ; connexion / reconnexion calmes avec leur durée ; rien en `ready`, en
  mode local ni sans bloc ;
- le nom de l'assistant : celui du PA là où la page nomme déjà l'assistant (Chat, ligne Agent du sous-menu JARVIS) ;
  « Jarvis » en mode local ;
- la page sert le module, la puce et ses branchements (battement de statut, verrous de l'agent local et de
  l'architecture vocale).
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from jarvis.runtime.control_center import (
    ASSISTANT_SCRIPT_FILE, ASSISTANT_SCRIPT_MARKER, JARVIS_WHEEL_SCRIPT_FILE,
)

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "jarvis" / "runtime"
MODULE = RUNTIME / ASSISTANT_SCRIPT_FILE
WHEEL = RUNTIME / JARVIS_WHEEL_SCRIPT_FILE
PAGE = RUNTIME / "control_center.html"
FIXTURES = ROOT / "tests" / "fixtures" / "symphonia_assistant"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"assistant_status_{name}.json").read_text(encoding="utf-8"))


def run(tmp_path: Path, body: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / "assistant.js"
    script.write_text(
        f"require({json.dumps(str(MODULE))});const A=globalThis.JarvisAssistantStatus;\n"
        f"const W=require({json.dumps(str(WHEEL))});\n"
        "const out=v=>process.stdout.write(JSON.stringify(v));\n"
        f"const F={{ready:{json.dumps(fixture('ready'))},degraded:{json.dumps(fixture('degraded'))},"
        f"local:{json.dumps(fixture('local'))}}};\n" + body,
        encoding="utf-8",
    )
    done = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_degraded_is_red_persistent_with_the_reason_the_next_attempt_and_since(tmp_path):
    # Fixture : depuis 18:05:00, nouvel essai à 18:05:08, 4 tentatives. Page à 18:05:03.
    view = run(tmp_path, "out(A.project(F.degraded,Date.parse('2026-11-27T18:05:03Z')))")
    assert view["visible"] is True and view["tone"] == "bad"
    assert view["title"] == "SYMPHONIA INACCESSIBLE · MODE DÉGRADÉ"
    assert view["message"] == "Symphonia est injoignable. Je réessaie automatiquement."
    assert view["next"] == "Nouvel essai dans 5 s · 4 tentatives · depuis 3 s"
    assert view["reason"] == "symphonia_unreachable" and view["name"] == "Alfred"


def test_the_countdown_says_when_the_attempt_is_running_and_credentials_wait_for_a_link(tmp_path):
    got = run(tmp_path, """
      const late=A.project(F.degraded,Date.parse('2026-11-27T18:07:10Z'));
      const auth=A.project({...F.degraded,reason:'auth_required',next_attempt_at:null,attempts:0,
        message:'Je ne suis pas connecté à Symphonia : il faut un nouveau lien de connexion.'},Date.parse('2026-11-27T18:05:30Z'));
      out({late:late.next,auth:auth.next,authMessage:auth.message});""")
    assert got["late"] == "Nouvel essai en cours… · 4 tentatives · depuis 2 min 10 s"
    assert got["auth"] == "En attente d’un nouveau lien de connexion · depuis 30 s"
    assert got["authMessage"].startswith("Je ne suis pas connecté")


def test_connecting_and_reconnecting_are_calm_and_timed_ready_and_local_show_nothing(tmp_path):
    got = run(tmp_path, """
      const at=Date.parse('2026-11-27T18:00:07Z');
      out({re:A.project({...F.ready,connection:'reconnecting',session_id:null,attempts:1},at),
           co:A.project({...F.ready,connection:'connecting',pa:null,session_id:null},at),
           ready:A.project(F.ready,at),local:A.project(F.local,at),none:A.project(null,at),
           odd:A.project({...F.ready,connection:'unknown_state'},at)});""")
    assert got["re"]["tone"] == "calm" and got["re"]["title"] == "RECONNEXION À SYMPHONIA"
    assert got["re"]["next"] == "tentative 1 · depuis 7 s"
    assert got["co"]["title"] == "CONNEXION À SYMPHONIA" and got["co"]["message"].startswith("Ouverture de la session")
    for key in ("ready", "local", "none", "odd"):
        assert got[key]["visible"] is False, key


def test_the_assistant_is_named_after_the_selected_pa_only_in_assistant_mode(tmp_path):
    got = run(tmp_path, """
      const before=A.name();A.remember(F.ready);const ready=A.name();
      A.remember(F.degraded);const degraded=A.name();A.remember(F.local);const local=A.name();
      A.remember({...F.ready,pa:null});const unnamed=A.name();
      out({before,ready,degraded,local,unnamed});""")
    assert got == {"before": "Maestro", "ready": "Alfred", "degraded": "Alfred", "local": "Maestro", "unnamed": "Maestro"}


def test_the_jarvis_wheel_names_the_pa_as_the_agent_in_assistant_mode(tmp_path):
    got = run(tmp_path, """
      const S={voice_state:'idle',voice_online:true,manual_wake_key:'f9',voice_turn_mode:'auto',agent_cli:'claude',
        agent:{name:'Claude',state:'stopped'},subagents:{active:0}};
      const row=s=>W.jarvisItemsOf(W.factsOf(s,'ok')).find(r=>r.id==='agent');
      const lock={active:true,symphonia_origin:'https://symphonia.example.com'};
      out({local:row(S),ready:row({...S,assistant:F.ready,assistant_containment:lock}),
           degraded:row({...S,assistant:F.degraded,assistant_containment:lock}),
           coreDown:row({...S,assistant:F.local,assistant_containment:lock})});""")
    assert got["local"]["label"] == "Agent : Claude"
    assert got["ready"]["label"] == "Agent : Alfred" and got["ready"]["note"] == "prêt"
    assert "Symphonia (https://symphonia.example.com)" in got["ready"]["detail"]
    assert "l’agent local ne répond pas" in got["ready"]["detail"]
    assert got["degraded"]["note"] == "inaccessible · mode dégradé" and got["degraded"]["tone"] == "error"
    assert got["coreDown"]["label"] == "Agent : assistant Symphonia" and got["coreDown"]["tone"] == "unknown"


def test_the_page_serves_the_module_the_chip_and_its_wiring():
    html = PAGE.read_text(encoding="utf-8")
    assert ASSISTANT_SCRIPT_MARKER in html
    assert 'id="assistantBanner" role="status"' in html and 'class="live-banner assistant-banner"' in html
    assert "renderAssistant(s.assistant);applyAssistantContainment(s.assistant_containment)" in html
    assert "setInterval(tickAssistant,1000)" in html  # le compte à rebours avance entre deux battements
    # Agent local fermé : pas de champ « Message direct au brain », Démarrer / Redémarrer / Console désactivés.
    assert "if(assistantLocked())return `<div class=\"notice\"" in html
    assert "disabled:armed||locked" in html and "disabled:c.supported===false||locked" in html
    # Architecture vocale verrouillée, pile de compatibilité laissée (elle EST la pile de la voix dans ce mode).
    assert '<fieldset class="assistant-locked" disabled>' in html and "item.id==='voice_arch'" in html
    chat = (RUNTIME / "control_center_chat.js").read_text(encoding="utf-8")
    assert "root.JarvisAssistantStatus.name()" in chat
    # Jamais tronqué : aucun ellipsis ni line-clamp dans la puce.
    module = MODULE.read_text(encoding="utf-8")
    assert "line-clamp" not in html.split("Mode assistant Symphonia (docs/symphonia-assistant-mode.md § 8)")[1][:1500]
    assert "text-overflow" not in module


def test_the_lock_notices_name_the_pa_naturally_even_before_its_name_is_known(tmp_path):
    """Revue de la Slice 07 : sans nom de PA, l'avis disait « votre assistant (Maestro) par Maestro Core »."""

    got = run(tmp_path, """
      const before=A.phrase();A.remember(F.ready);const ready=A.phrase();
      A.remember({...F.degraded,pa:null});const unnamed=A.phrase();A.remember(F.local);const local=A.phrase();
      out({before,ready,unnamed,local});""")
    assert got == {"before": "votre assistant Symphonia", "ready": "votre assistant Alfred",
                   "unnamed": "votre assistant Symphonia", "local": "votre assistant Symphonia"}
    html = PAGE.read_text(encoding="utf-8")
    assert "votre assistant (" not in html and "JarvisAssistantStatus.name():'l’assistant'" not in html
    # Avis d'Architecture & compatibilité (Slice 04 de maestro-duplex-live11-custom-voices) : il ne dit plus « chaque
    # phrase part … en conversation continue », faux depuis que Duplex est le défaut du mode assistant (Slice 02).
    assert "Mode assistant Symphonia : ${esc(window.JarvisAssistantStatus?JarvisAssistantStatus.phrase():'votre assistant Symphonia')} est seul à répondre sur le fond, par Maestro Core." in html
    assert "Mode assistant Symphonia : ${esc(window.JarvisAssistantStatus?JarvisAssistantStatus.phrase():'votre assistant Symphonia')} répond par Maestro Core." in html


def test_only_the_assistant_agent_row_of_the_wheel_wraps_instead_of_being_cut(tmp_path):
    """Le nom du PA est de longueur libre : la ligne Agent passe à la ligne (jamais « … ») ; les autres lignes et la
    ligne Agent du mode local gardent leur ligne unique."""

    got = run(tmp_path, """
      const S={voice_state:'idle',voice_online:true,manual_wake_key:'f9',voice_turn_mode:'auto',agent_cli:'claude',
        agent:{name:'Claude',state:'stopped'},subagents:{active:0}};
      const lock={active:true,symphonia_origin:'https://symphonia.example.com'};
      const rows=s=>Object.fromEntries(W.jarvisItemsOf(W.factsOf(s,'ok')).map(r=>[r.id,r.wrap===true]));
      out({local:rows(S),assistant:rows({...S,assistant:{...F.degraded,pa:null},assistant_containment:lock})});""")
    assert got["assistant"] == {"voice": False, "wake": False, "agent": True, "subagents": False, "voice_settings": False}
    assert not any(got["local"].values())
    wheel = (RUNTIME / "control_center_tool_wheel.js").read_text(encoding="utf-8")
    assert "if(spec.wrap===true)b.setAttribute('data-tw-wrap','')" in wheel
    assert ".tw-item[data-tw-wrap] .tw-note{overflow:visible;text-overflow:clip;white-space:normal" in wheel


# ---------------------------------------------------------------------- accueil demandé par la page (Slice 03 mhw, § 9.5)


def test_the_page_asks_for_the_welcome_at_once_only_when_no_voice_will_say_it(tmp_path):
    got = run(tmp_path, """
      const Wl=globalThis.JarvisAssistantWelcome, t0=Date.parse('2026-11-30T18:00:00Z');
      const steps=[];
      // Mode local, connexion pas prête : rien.
      let m=Wl.memo();
      steps.push(Wl.step(m,F.local,t0).do, Wl.step(m,{...F.ready,connection:'connecting'},t0).do);
      // Prête : lire l'état de la voix d'abord (une fois).
      steps.push(Wl.step(m,F.ready,t0).do);
      const silent=['off','stopping','degraded','not_running'].map(s=>{const k=Wl.memo();Wl.step(k,F.ready,t0);return Wl.probed(k,s)});
      const sleeping=Wl.probed(m,'sleep');
      // La Voix tourne : la page attend la grâce (la Voix l'a demandé), puis demande quand même (idempotent).
      steps.push(Wl.step(m,F.ready,t0+44000).do, Wl.step(m,F.ready,t0+45000).do);
      out({steps,silent,sleeping,unknown:Wl.probed(Wl.memo(),null),grace:Wl.WELCOME.graceMs});
    """)
    assert got["steps"] == ["wait", "wait", "probe", "wait", "request"]
    assert [item["do"] for item in got["silent"]] == ["request"] * 4
    assert got["silent"][0]["reason"] == "voice_off" and got["sleeping"] == {"do": "wait"}
    assert got["unknown"] == {"do": "wait"} and got["grace"] == 45000


def test_the_page_settles_once_and_retries_a_refusal_a_bounded_number_of_times(tmp_path):
    got = run(tmp_path, """
      const Wl=globalThis.JarvisAssistantWelcome, t0=1000000;
      const done=Wl.memo();Wl.step(done,F.ready,t0);Wl.probed(done,'off');
      const ok=[Wl.settled(done,202,null,t0),Wl.step(done,F.ready,t0+1).do];
      const local=Wl.memo();Wl.step(local,F.ready,t0);Wl.probed(local,'off');
      const localMode=Wl.settled(local,409,'assistant_welcome_local_mode',t0);
      const busy=Wl.memo();Wl.step(busy,F.ready,t0);Wl.probed(busy,'off');
      const verdicts=[Wl.settled(busy,409,'assistant_welcome_not_ready',t0)];
      const between=Wl.step(busy,F.ready,t0+5000).do, after=Wl.step(busy,F.ready,t0+10000).do;
      verdicts.push(Wl.settled(busy,0,'network_error',t0+10000),Wl.settled(busy,503,'core_unreachable',t0+20000));
      out({ok,localMode,verdicts,between,after,last:Wl.step(busy,F.ready,t0+99999).do});
    """)
    assert got["ok"] == ["done", "wait"] and got["localMode"] == "done"
    assert got["verdicts"] == ["retry", "retry", "gave_up"]
    assert (got["between"], got["after"], got["last"]) == ("wait", "request", "wait")


def test_the_page_runs_the_welcome_gate_on_every_status_beat():
    html = PAGE.read_text(encoding="utf-8")
    assert "if(window.JarvisAssistantWelcome)JarvisAssistantWelcome.gate(block);" in html
    module = MODULE.read_text(encoding="utf-8")
    # Le navigateur ne choisit pas qui demande : le relais force `requested_by: "page"` ; la voix est lue, pas devinée.
    assert "fetch('/api/assistant/welcome',{method:'POST'" in module and "fetch('/api/voice/lifecycle')" in module
