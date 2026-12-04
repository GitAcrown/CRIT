"""CRIT Wrapped : écran de la rétrospective de l'année, ouvert depuis /carnet."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import discord

from ..constants import TYPE_STATS
from ..emojis import (
    LVL_LEGENDE,
    PLANNING,
    REVIEW_ACCLAIMED,
    REVIEW_BOMB,
    REVIEW_DOWN,
    REVIEW_UP,
    TITLE_COLLECTION,
    TWIN,
)
from ..formatting import (
    format_rating_graph,
    format_score,
    hit_from_row,
    mention_of,
    type_emoji,
    type_label,
    user_display,
)
from ..providers import MediaHit
from ..quests import MONTH_NAMES
from ..wrapped import Gap, member_wrapped, MemberWrapped, Note, server_wrapped, ServerWrapped, WorkStat
from .actions import share_button_kwargs
from .base import publish_layout_message, ReviewsLayout, sep_tight, sep_wide, TabButton
from .fiche import section_with_thumbnail, works_gallery
from .session import OpenFicheSelect

if TYPE_CHECKING:
    from ..reviews import Reviews
    from .profile import ProfileView


def _plural(count: int, word: str) -> str:
    return f"**{count}** {word}{'s' if count > 1 else ''}"


def _types_line(by_type: Counter[str]) -> str:
    return "  ·  ".join(
        f"{type_emoji(kind)} **{by_type[kind]}** {singular if by_type[kind] == 1 else plural}"
        for kind, singular, plural in TYPE_STATS
        if by_type[kind]
    )


def _work_title(hit: MediaHit) -> str:
    return f"**{hit.title}**" + (f" ({hit.year})" if hit.year else "")


class WrappedButton(discord.ui.Button):
    """Dernier onglet du carnet, en décembre et janvier : ouvre la rétrospective dans le même message."""

    def __init__(self, parent: "ProfileView", year: int):
        super().__init__(
            label=str(year),
            emoji=discord.PartialEmoji.from_str(TITLE_COLLECTION),
            style=discord.ButtonStyle.success,
        )
        self._hub = parent
        self._year = year

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        hub = self._hub
        view = WrappedView(hub.cog, hub.guild, hub.member, viewer_id=hub.viewer_id, year=self._year)
        view.star_skin = hub.star_skin
        await view.load()
        await hub.open(interaction, view)


class WrappedShareButton(discord.ui.Button):
    def __init__(self, parent: "WrappedView"):
        super().__init__(**share_button_kwargs())
        self._hub = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(*self._hub.content(), accent_colour=self._hub.accent_colour))
        message = await publish_layout_message(interaction, view)
        if message is None:
            self._hub.notice = "**Erreur ·** Impossible de publier cette rétrospective."
        else:
            self._hub.notice = f"**Partagé ·** {message.jump_url}"
        self._hub._build()
        await self._hub.push(interaction)


class WrappedView(ReviewsLayout):
    """Rétrospective de l'année : le membre, puis le serveur."""

    def __init__(
        self,
        cog: "Reviews",
        guild: discord.Guild,
        member: discord.Member | discord.User,
        *,
        viewer_id: int,
        year: int,
    ):
        super().__init__()
        self.cog = cog
        self.guild = guild
        self.member = member
        self.viewer_id = viewer_id
        self.year = year
        self.tab = "membre"
        self.mine = MemberWrapped()
        self.server = ServerWrapped()

    async def load(self) -> None:
        rows = await self.cog.load_wrapped_rows(self.guild, self.member.id)
        self.mine = member_wrapped(rows, self.year, self.member.id)
        self.server = server_wrapped([row for row in rows if row["on_server"]], self.year)

    async def on_return(self, interaction: discord.Interaction) -> None:
        await self.load()  # une note a pu changer depuis la fiche
        self._build()
        await self.push(interaction)

    # ------------------------------------------------------------------
    # Membre
    # ------------------------------------------------------------------

    def _gap_text(self, emoji: str, title: str, gap: Gap) -> str:
        hit = hit_from_row(gap.note.row)
        return (
            f"{emoji} **{title}**\n"
            f"{self.stars_compact(gap.note.rating)}  {_work_title(hit)}\n"
            f"-# Les autres : {format_score(gap.others, average=True)}"
        )

    def _member_content(self) -> list[discord.ui.Item]:
        mine = self.mine
        _name, avatar = user_display(self.guild, self.cog.bot, self.member.id)
        header = [f"## CRIT Wrapped {self.year}", mention_of(self.guild, self.cog.bot, self.member.id)]
        if not mine.notes:
            return [
                section_with_thumbnail("\n".join(header), avatar),
                sep_wide(),
                discord.ui.TextDisplay(f"*Aucune note en {self.year}.*"),
            ]
        header.append(f"{_plural(len(mine.notes), 'note')}  ·  moyenne **{format_score(mine.average, average=True)}**")
        header.append(_types_line(mine.by_type))
        body: list[discord.ui.Item] = [section_with_thumbnail("\n".join(header), avatar), sep_wide()]

        body.append(discord.ui.TextDisplay("\n".join([
            f"### Top {len(mine.top)}" if len(mine.top) > 1 else "### Favori",
            *(
                f"**{index}.** {self.stars_compact(note.rating)}  {_work_title(hit_from_row(note.row))}"
                for index, note in enumerate(mine.top, start=1)
            ),
        ])))
        gallery = works_gallery([(hit_from_row(note.row), note.rating) for note in mine.top])
        if gallery is not None:
            body.append(gallery)
        body.append(sep_wide())

        assert mine.month is not None
        month, count = mine.month
        facts = [f"{PLANNING} **Mois le plus actif**\n{MONTH_NAMES[month - 1].capitalize()}  ·  {_plural(count, 'note')}"]
        if mine.generous:
            facts.append(self._gap_text(REVIEW_UP, "Note la plus généreuse", mine.generous))
        if mine.severe:
            facts.append(self._gap_text(REVIEW_DOWN, "Note la plus sévère", mine.severe))
        if mine.twin:
            facts.append(
                f"{TWIN} **Jumeau de goût**\n{mention_of(self.guild, self.cog.bot, mine.twin.user_id)}\n"
                f"-# {mine.twin.percent:.0f} % d'accord · {mine.twin.overlap} œuvres en commun"
            )
        for index, fact in enumerate(facts):
            if index:
                body.append(sep_tight())
            body.append(discord.ui.TextDisplay(fact))
        body.append(sep_wide())
        body.append(discord.ui.TextDisplay(format_rating_graph([(None, note.row) for note in mine.notes])))
        return body

    # ------------------------------------------------------------------
    # Serveur
    # ------------------------------------------------------------------

    def _voter(self, note: Note) -> str:
        return f"{format_score(note.rating)} par {mention_of(self.guild, self.cog.bot, note.user_id)}"

    def _work_item(self, emoji: str, title: str, work: WorkStat, detail: str) -> discord.ui.Item:
        hit = hit_from_row(work.row)
        return section_with_thumbnail(
            f"{emoji} **{title}**\n{_work_title(hit)}\n-# {type_label(hit.media_type)}\n{detail}",
            hit.poster_url,
        )

    def _server_content(self) -> list[discord.ui.Item]:
        server = self.server
        icon = self.guild.icon.url if self.guild.icon else None
        header = [f"## CRIT Wrapped {self.year}", f"**{self.guild.name}**"]
        if not server.count:
            return [
                section_with_thumbnail("\n".join(header), icon),
                sep_wide(),
                discord.ui.TextDisplay(f"*Aucune note en {self.year}.*"),
            ]
        header.append(
            f"{_plural(server.count, 'note')}  ·  {_plural(server.raters, 'membre')}  ·  "
            f"moyenne **{format_score(server.average, average=True)}**"
        )
        header.append(_types_line(server.by_type))
        body: list[discord.ui.Item] = [section_with_thumbnail("\n".join(header), icon), sep_wide()]
        if server.best:
            body.append(self._work_item(
                REVIEW_ACCLAIMED, "Œuvre la mieux notée", server.best,
                f"{self.stars(server.best.average)}  **{format_score(server.best.average, average=True)}**"
                f"  ·  {_plural(server.best.count, 'note')}",
            ))
            body.append(sep_tight())
        if server.divisive:
            body.append(self._work_item(
                REVIEW_BOMB, "Œuvre la plus clivante", server.divisive,
                f"{self._voter(server.divisive.highest)}\n{self._voter(server.divisive.lowest)}",
            ))
            body.append(sep_tight())
        body.append(discord.ui.TextDisplay("\n".join([
            f"{LVL_LEGENDE} **Membres les plus actifs**" if len(server.podium) > 1 else f"{LVL_LEGENDE} **Membre le plus actif**",
            *(
                f"**{index}.** {mention_of(self.guild, self.cog.bot, user_id)}  ·  {_plural(count, 'note')}"
                for index, (user_id, count) in enumerate(server.podium, start=1)
            ),
        ])))
        return body

    # ------------------------------------------------------------------
    # Menu
    # ------------------------------------------------------------------

    def content(self) -> list[discord.ui.Item]:
        return self._server_content() if self.tab == "serveur" else self._member_content()

    def _works(self) -> list[Note | WorkStat]:
        if self.tab == "serveur":
            picks = [self.server.best, self.server.divisive]
        else:
            gaps = [gap.note for gap in (self.mine.generous, self.mine.severe) if gap]
            picks = [*self.mine.top, *gaps]
        works = {int(pick.row["media_id"]): pick for pick in picks if pick is not None}
        return list(works.values())

    def _build(self) -> None:
        name, _avatar = user_display(self.guild, self.cog.bot, self.member.id)
        tabs = discord.ui.ActionRow(
            TabButton(self, "membre", name[:80]),
            TabButton(self, "serveur", "Serveur"),
        )
        works = self._works()
        rows = []
        if works:
            rows.append(discord.ui.ActionRow(OpenFicheSelect(
                self,
                [hit_from_row(work.row) for work in works],
                descriptions=[
                    f"{type_label(work.row['media_type'])} · "
                    + (format_score(work.rating) if isinstance(work, Note) else format_score(work.average, average=True))
                    for work in works
                ],
            )))
        self.set_layout(self.content(), *rows, above=[tabs])
        # Chacun partage sa propre rétrospective ; celle du serveur est à tout le monde.
        shareable = self.server.count if self.tab == "serveur" else (
            self.mine.notes and self.viewer_id == self.member.id
        )
        if shareable:
            self.add_item(discord.ui.ActionRow(WrappedShareButton(self)))
