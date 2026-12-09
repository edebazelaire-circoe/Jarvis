"""Les messages qui envoient quelque part dans les Réglages nomment une destination qui existe (passe de finitions avant
la Slice 10 de jarvis-settings-ui-reorganization ; QA Slice 09, N2, mutations Q6-Q8).

Les catégories et les sections sont lues dans la page servie, telles que le registre vivant les tient (un vrai Chrome
contre un vrai Control Center isolé : aucune liste recopiée ici). Chaque « Réglages › Catégorie [› Section] » écrit dans
le code servi ou les messages du serveur doit y correspondre ; un message coupé en fin de ligne doit être le début d'un
libellé réel. Les messages corrigés par la Slice 09 (erreurs de Voice, refus de présentation, refus du tableau) sont
comptés : les remettre sur un onglet disparu fait échouer ce test.

Deux éditions, deux noms possibles pour une même page (`docs/settings/navigation-registry.md` § Édition produit) : la
page des clés s'appelle « Plugins & MCP » dans l'édition complète et « Connexions » dans l'édition produit. Une mention
écrite en dur doit nommer un libellé que la personne voit dans l'une des deux ; une page qui change de nom selon
l'édition se nomme par le registre (`JarvisSettingsRegistry.categoryLabel` dans la page) ou par
`jarvis/runtime/settings_pages.py` côté serveur, dont la table est comparée ici au registre servi, édition par édition.

Se saute si Chrome ou node manque.
"""

from __future__ import annotations

import re
from pathlib import Path

from jarvis.runtime.settings_pages import CATEGORY_LABELS, SECTION_LABELS, settings_destination
from tests.unit.test_wake_word_settings_browser import click, drive, eval_, got, served, wait  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SOURCES = sorted([*ROOT.joinpath("jarvis").rglob("*.py"), *ROOT.joinpath("jarvis", "runtime").glob("*.js"),
                  ROOT / "jarvis" / "runtime" / "control_center.html"])
#: Messages corrigés par la Slice 09, et combien de fois chaque fichier nomme une destination des Réglages.
CORRECTED = {
    # architecture vocale illisible, Gemini Live hors continuous_brain ; Gemini Live refusée en mode assistant Symphonia
    # (docs/symphonia-assistant-mode.md § 3 : la pile se choisit dans Architecture & compatibilité). La clé manquante
    # nomme sa page par `settings_destination` (son nom change avec l'édition) : elle n'est plus écrite en dur.
    "jarvis/app.py": 3,
    "jarvis/runtime/presentation_runtime.py": 2,  # LEGACY_REFUSAL_MESSAGE, DUPLEX_REFUSAL_MESSAGE
    "jarvis/runtime/control_center_boards.js": 1,  # refus du mode PRESENTATION
}
#: Chaque catégorie avec ses libellés des deux éditions : celui de l'édition complète, puis celui de l'édition produit
#: (`categoryLabel` quand les surfaces de développement sont cachées ; une catégorie cachée garde le sien).
LIVE = """(()=>{const R=window.JarvisSettingsRegistry,product={developerSurfaces:'hidden'};
  return R.CATEGORIES.map(c=>({id:c.id,label:c.label,labels:[...new Set([c.label,R.categoryLabel(c.id,product,R.page),
    ...(c.product&&c.product.widened?[c.product.widened.label]:[])])],
    full:R.categoryLabel(c.id,{developerSurfaces:'visible'},R.page),product:R.categoryLabel(c.id,product,R.page),
    sections:R.page.sections(c.id).map(s=>s.label),sectionIds:R.page.sections(c.id).map(s=>s.id)}))})()"""
MARK = "Réglages › "


def destinations(text: str):
    """Chaque mention, avec le reste de sa ligne."""
    for match in re.finditer(re.escape(MARK), text):
        end = text.find("\n", match.end())
        yield text[match.end(): end if end >= 0 else len(text)]


def check(rest: str, live: list[dict]) -> str | None:
    """`None` si la mention correspond au registre vivant (un libellé de l'une des deux éditions), sinon la raison."""
    found = next(((c, label) for c in live for label in c.get("labels", [c["label"]]) if rest.startswith(label)), None)
    if found is None:
        return "catégorie inconnue"
    category, label = found
    after = rest[len(label):]
    if not after.startswith(" › "):
        return None
    tail = after[3:]
    if any(tail.startswith(label) for label in category["sections"]):
        return None
    cut = tail.rstrip().rstrip("\"'`").rstrip()
    if cut and tail.strip().rstrip("\"'`") == cut and any(label.startswith(cut) for label in category["sections"]):
        return None  # message coupé en fin de ligne : le début d'un libellé réel
    return "section inconnue dans " + category["label"]


async def test_every_settings_destination_named_in_messages_exists(served):
    out = await drive(served.url, [{"width": 1440, "height": 900, "actions": [
        wait("!!window.JarvisSettingsRegistry&&window.JarvisSettingsRegistry.page.sections('advanced_diagnostics').length>3", 8000),
        eval_(LIVE, "live"),
    ]}])
    live = got(out["steps"][0], "live")
    assert len(live) == 6 and all(c["sections"] for c in live), live
    wrong, counts = [], {}
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for rest in destinations(text):
            counts[rel] = counts.get(rel, 0) + 1
            reason = check(rest, live)
            if reason:
                wrong.append((rel, rest[:90], reason))
    assert wrong == [], wrong
    for rel, expected in CORRECTED.items():
        assert counts.get(rel, 0) == expected, (rel, counts.get(rel, 0))
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"onglet (« )?(Mode vocal|API Keys|Expérimental)", text), rel
    # La table du serveur nomme chaque page comme le registre servi, dans chaque édition, et ses sections existent.
    by_id = {c["id"]: c for c in live}
    for category, (full, product) in CATEGORY_LABELS.items():
        assert (by_id[category]["full"], by_id[category]["product"]) == (full, product), category
        for section, label in SECTION_LABELS.items():
            assert section in by_id[category]["sectionIds"] and label in by_id[category]["sections"], section
    assert settings_destination("connections", "providers", developer_surfaces=True) == "Réglages › Plugins & MCP › Fournisseurs"
    assert settings_destination("connections", "providers", developer_surfaces=False) == "Réglages › Connexions › Fournisseurs"
    assert out["console"] == [], out["console"]


def test_the_checker_refuses_a_removed_tab_and_an_unknown_section():
    live = [{"id": "advanced_diagnostics", "label": "Avancé & diagnostic", "sections": ["Architecture & compatibilité"]},
            {"id": "connections", "label": "Connexions", "sections": ["Fournisseurs"]}]
    assert check("Avancé & diagnostic › Architecture & compatibilité, puis relancez Voice.", live) is None
    assert check("Avancé & diagnostic › Architecture &", live) is None  # coupé en fin de ligne
    assert check("Connexions du Control Center, ", live) is None
    assert check("Mode vocal", live) == "catégorie inconnue"
    assert check("Avancé & diagnostic › Mode vocal", live) == "section inconnue dans Avancé & diagnostic"
    both = [{"id": "connections", "label": "Plugins & MCP", "labels": ["Plugins & MCP", "Connexions"],
             "sections": ["Fournisseurs"]}]
    assert check("Connexions › Fournisseurs.", both) is None and check("Plugins & MCP › Fournisseurs", both) is None
    assert check("Connexions › Clés", both) == "section inconnue dans Plugins & MCP"
