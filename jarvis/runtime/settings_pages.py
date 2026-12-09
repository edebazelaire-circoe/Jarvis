"""Le chemin d'une page des Réglages tel que la personne le lit, dans l'édition de ce processus.

Les libellés appartiennent au registre de la page (`control_center_settings_registry.js`, `CATEGORIES` : `label`, et
`product.label` quand l'édition cache les surfaces de développement ; `docs/settings/navigation-registry.md`
§ Édition produit). Une catégorie peut donc porter deux noms : la page des clés s'appelle « Plugins & MCP » dans
l'édition complète et « Connexions » dans l'édition produit. Un message du serveur qui envoie la personne vers une telle
page la nomme par `settings_destination`, jamais par un libellé recopié ; la page, elle, demande le libellé au registre
(`JarvisSettingsRegistry.categoryLabel`). `tests/unit/test_settings_message_destinations_browser.py` compare cette
table au registre servi, dans les deux éditions.
"""

from __future__ import annotations

from collections.abc import Mapping

from jarvis.domain.errors import ConfigurationError

#: Catégorie → (libellé de l'édition complète, libellé quand l'édition cache les surfaces de développement).
CATEGORY_LABELS: Mapping[str, tuple[str, str]] = {
    "connections": ("Plugins & MCP", "Connexions"),
}
#: Section → son libellé (le même dans les deux éditions).
SECTION_LABELS: Mapping[str, str] = {
    "providers": "Fournisseurs",
}
SEPARATOR = " › "


def developer_surfaces_shown(environ: Mapping[str, str] | None = None) -> bool:
    """Vrai quand ce processus montre les surfaces de développement (édition complète ou mode développeur)."""

    from jarvis.runtime.product_edition_env import process_edition

    try:
        return process_edition(environ).developer_surfaces
    except ConfigurationError:
        # Argued: an unreadable edition stops Core at start-up with its own error; a message that only names a page
        # keeps the full edition's label rather than failing the message it belongs to.
        return True


def settings_destination(category: str, *sections: str, developer_surfaces: bool | None = None) -> str:
    """Le chemin « Réglages », page, section éventuelle, joints par `SEPARATOR`, avec les libellés que la personne voit.

    `KeyError` pour une catégorie ou une section absente des tables.
    """

    shown = developer_surfaces_shown() if developer_surfaces is None else developer_surfaces
    full, product = CATEGORY_LABELS[category]
    return SEPARATOR.join(["Réglages", full if shown else product, *(SECTION_LABELS[name] for name in sections)])
