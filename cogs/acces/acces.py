"""Accès des applications (Iocast…) au carnet, approuvés depuis Discord.

  /appairer CODE   approuver ou refuser la demande d'une application (le code qu'elle affiche)
  /applications    les applications connectées au compte, et « Retirer » pour couper l'accès

Quand l'application a donné l'identifiant Discord du membre, la demande lui arrive aussi en
message privé. Les boutons Autoriser / Refuser survivent à un redémarrage du bot : la demande
vit dans la base (`api_pairings`), voir `core/acces.py`.
"""

from __future__ import annotations

import re
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import Database
from core import acces as acces_
from cogs.reviews.constants import NO_PINGS, logger as _logger

log = _logger.getChild("Acces")
TITRE = "### Connexion d'une application"


def _base(bot: commands.Bot) -> Database | None:
    reviews = bot.get_cog("Reviews")
    return getattr(reviews, "base", None)


def _carte_demande(demande: Any) -> discord.ui.LayoutView:
    nom = discord.utils.escape_markdown(str(demande["label"]))
    permissions = acces_.permissions_effectives(demande["permissions"] if "permissions" in demande.keys() else None)
    droits = "\n".join(f"• {acces_.LIBELLES_PERMISSIONS[p]}" for p in permissions)
    texte = (
        f"{TITRE}\n"
        f"**{nom}** demande l'accès à ton carnet CRIT.\n"
        f"Code : `{demande['user_code']}` · il doit être celui affiché par l'application.\n"
        f"**Accès demandés**\n{droits or 'Aucun accès au carnet.'}\n"
        f"-# Ce n'est pas toi qui viens de la lancer ? Refuse. La demande expire <t:{int(demande['expires_at'])}:R>."
    )
    vue = discord.ui.LayoutView(timeout=None)
    vue.add_item(discord.ui.Container(
        discord.ui.TextDisplay(texte),
        discord.ui.ActionRow(
            BoutonDecision(int(demande["id"]), True),
            BoutonDecision(int(demande["id"]), False),
        ),
    ))
    return vue


def _carte_texte(texte: str) -> discord.ui.LayoutView:
    vue = discord.ui.LayoutView(timeout=None)
    vue.add_item(discord.ui.Container(discord.ui.TextDisplay(texte)))
    return vue


class BoutonDecision(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"crit:acces:(?P<id>\d+):(?P<choix>oui|non)",
):
    def __init__(self, demande_id: int, accepter: bool) -> None:
        super().__init__(
            discord.ui.Button(
                label="Autoriser" if accepter else "Refuser",
                style=discord.ButtonStyle.green if accepter else discord.ButtonStyle.secondary,
                custom_id=f"crit:acces:{demande_id}:{'oui' if accepter else 'non'}",
            )
        )
        self.demande_id = demande_id
        self.accepter = accepter

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(int(match["id"]), match["choix"] == "oui")

    async def callback(self, interaction: discord.Interaction) -> None:
        db = _base(interaction.client)  # type: ignore[arg-type]
        if db is None:
            await interaction.response.send_message("CRIT redémarre : réessaie dans un instant.", ephemeral=True)
            return
        demande = await acces_.demande_par_id(db, self.demande_id)
        user_id = await acces_.compte_discord(db, interaction.user.id)
        resultat = await acces_.decider(db, self.demande_id, user_id, self.accepter)
        nom = discord.utils.escape_markdown(str(demande["label"])) if demande else "L'application"
        if resultat == "approved":
            log.info("Accès accordé à « %s » pour %s", demande["label"] if demande else "?", user_id)
            texte = f"{TITRE}\n✓ **{nom}** est connectée à ton carnet.\n-# Pour la déconnecter : /applications."
        elif resultat == "denied":
            texte = f"{TITRE}\nDemande de **{nom}** refusée."
        elif resultat == "autre_membre":
            await interaction.response.send_message("Cette demande est adressée à un autre membre.", ephemeral=True)
            return
        elif resultat == "deja_traitee":
            texte = f"{TITRE}\nCette demande a déjà reçu une réponse."
        else:
            texte = f"{TITRE}\nDemande expirée : relance la connexion depuis l'application."
        await interaction.response.edit_message(view=_carte_texte(texte))


class VueApplications(discord.ui.LayoutView):
    """/applications : une carte, chaque application avec « Retirer » à côté d'elle."""

    def __init__(self, db: Database, user_id: int, jetons: list[Any], avis: str = ""):
        super().__init__(timeout=600)
        self.db = db
        self.user_id = user_id
        items: list[discord.ui.Item] = [discord.ui.TextDisplay("### Applications connectées")]
        if not jetons:
            items.append(discord.ui.TextDisplay(
                "Aucune application n'a accès à ton carnet.\n"
                "-# Pour en connecter une (Iocast…), lance la connexion depuis l'application puis tape /appairer CODE."
            ))
        for r in jetons:
            vu = f"utilisée <t:{int(r['last_used_at'])}:R>" if r["last_used_at"] else "jamais utilisée"
            bouton = discord.ui.Button(label="Retirer", style=discord.ButtonStyle.secondary)
            bouton.callback = self._retirer(int(r["id"]), str(r["label"]))
            items.append(discord.ui.Section(
                discord.ui.TextDisplay(
                    f"**{discord.utils.escape_markdown(str(r['label']))}**\n"
                    f"-# connectée <t:{int(r['created_at'])}:d> · {vu}"
                ),
                accessory=bouton,
            ))
        self.add_item(discord.ui.Container(*items))
        if avis:
            self.add_item(discord.ui.TextDisplay(f"-# {avis}"))

    def _retirer(self, jeton_id: int, nom: str):
        async def callback(interaction: discord.Interaction) -> None:
            ok = await acces_.revoquer_jeton(self.db, jeton_id, user_id=self.user_id)
            jetons = await acces_.jetons_de(self.db, self.user_id)
            avis = f"{nom} n'a plus accès à ton carnet." if ok else "Cette application était déjà déconnectée."
            await interaction.response.edit_message(view=VueApplications(self.db, self.user_id, jetons, avis))
        return callback


class Acces(commands.Cog):
    """Connexion des applications au carnet."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(BoutonDecision)
        self._prevenir.start()

    async def cog_unload(self) -> None:
        self._prevenir.cancel()
        self.bot.remove_dynamic_items(BoutonDecision)

    @app_commands.command(name="appairer")
    @app_commands.describe(code="Le code affiché par l'application, ex. K7F-2QX")
    async def appairer(self, interaction: discord.Interaction, code: str) -> None:
        """Connecter une application (Iocast…) à ton carnet avec le code qu'elle affiche."""
        db = _base(self.bot)
        if db is None:
            await interaction.response.send_message("CRIT redémarre : réessaie dans un instant.", ephemeral=True)
            return
        demande = await acces_.demande_par_code(db, code)
        if demande is None:
            await interaction.response.send_message(
                "Code inconnu ou expiré : relance la connexion depuis l'application.", ephemeral=True
            )
            return
        user_id = await acces_.compte_discord(db, interaction.user.id)
        if demande["requested_user_id"] is not None and int(demande["requested_user_id"]) != user_id:
            await interaction.response.send_message("Cette demande est adressée à un autre membre.", ephemeral=True)
            return
        await interaction.response.send_message(view=_carte_demande(demande), ephemeral=True)

    @app_commands.command(name="applications")
    async def applications(self, interaction: discord.Interaction) -> None:
        """Les applications connectées à ton carnet ; en retirer une coupe son accès."""
        db = _base(self.bot)
        if db is None:
            await interaction.response.send_message("CRIT redémarre : réessaie dans un instant.", ephemeral=True)
            return
        user_id = await acces_.compte_discord(db, interaction.user.id)
        jetons = await acces_.jetons_de(db, user_id)
        await interaction.response.send_message(view=VueApplications(db, user_id, jetons), ephemeral=True)

    @tasks.loop(seconds=5)
    async def _prevenir(self) -> None:
        """Demandes adressées à un membre (l'application a donné son identifiant) : message privé."""
        db = _base(self.bot)
        if db is None:
            return
        try:
            demandes = await acces_.demandes_a_notifier(db)
        except Exception:
            log.exception("Lecture des demandes d'accès impossible")
            return
        for demande in demandes:
            try:
                await acces_.marquer_notifiee(db, int(demande["id"]))  # une seule tentative
                discord_id = await acces_.discord_de(db, int(demande["requested_user_id"]))
                if discord_id is None:
                    continue
                user = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
                await user.send(view=_carte_demande(demande), allowed_mentions=NO_PINGS)
            except discord.HTTPException as exc:
                log.info("MP de connexion impossible (demande %s) : %s", demande["id"], exc)
            except Exception:
                log.exception("Demande d'accès %s : message privé impossible", demande["id"])

    @_prevenir.before_loop
    async def _attendre(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Acces(bot))
