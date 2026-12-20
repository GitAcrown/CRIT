"""Cartes du cog d'accès : elles se construisent et portent les bons boutons."""

from __future__ import annotations

import asyncio

from cogs.acces.acces import BoutonDecision, VueApplications, _carte_demande


def test_cartes():
    async def essai() -> None:
        demande = {"id": 7, "label": "Iocast · PC_salon", "user_code": "K7F-2QX", "expires_at": 1_800_000_000}
        carte = _carte_demande(demande)
        ids = [b.custom_id for b in carte.walk_children() if hasattr(b, "custom_id") and b.custom_id]
        assert ids == ["crit:acces:7:oui", "crit:acces:7:non"]
        texte = "".join(getattr(i, "content", "") for i in carte.walk_children())
        assert "K7F-2QX" in texte and "PC\\_salon" in texte  # nom échappé

        import re
        match = re.fullmatch(BoutonDecision.__discord_ui_compiled_template__, "crit:acces:12:non")
        assert match and match["id"] == "12" and match["choix"] == "non"

        vide = VueApplications(None, 1, [])  # type: ignore[arg-type]
        assert "Aucune application" in "".join(getattr(i, "content", "") for i in vide.walk_children())
        jetons = [{"id": 3, "label": "Iocast", "created_at": 1_790_000_000, "last_used_at": None}]
        pleine = VueApplications(None, 1, jetons, "Iocast n'a plus accès à ton carnet.")  # type: ignore[arg-type]
        boutons = [b for b in pleine.walk_children() if getattr(b, "label", None) == "Retirer"]
        assert len(boutons) == 1

    asyncio.run(essai())
