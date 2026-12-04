"""CRIT Wrapped : calculs de la rétrospective de l'année (membre et serveur), sans Discord.

L'année d'une note est celle de sa création, à l'heure de Paris. Exception : un import
(Letterboxd, IMDb) date toutes ses notes du jour de l'import ; elles ne comptent que si
l'œuvre a été vue dans l'année, au mois où elle a été vue.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import fmean, pstdev
from typing import Any, Iterable

from .constants import PARIS_TZ
from .formatting import experienced_from_row
from .progress import agreement_percent, MIN_AFFINITY_OVERLAP

TOP_SIZE = 5
PODIUM_SIZE = 3
IMPORT_BATCH = 3  # un import écrit toutes ses notes à la même seconde : personne n'en saisit 3 à la fois
MIN_GAP = 1.0  # écart avec la moyenne des autres pour parler de note généreuse ou sévère
MIN_SPLIT = 3.0  # écart entre la note la plus haute et la plus basse pour parler d'œuvre clivante


def wrapped_year(day: date | None = None) -> int | None:
    """Année à raconter : du 1er décembre à fin janvier, sinon None."""
    day = day or datetime.now(PARIS_TZ).date()
    if day.month == 12:
        return day.year
    if day.month == 1:
        return day.year - 1
    return None


@dataclass(frozen=True)
class Note:
    user_id: int
    media_id: int
    rating: float
    month: int
    row: Any  # ligne complète (critique + œuvre), pour l'affichage


@dataclass(frozen=True)
class Gap:
    """Note loin de celles des autres membres du serveur."""

    note: Note
    others: float  # moyenne des autres


@dataclass(frozen=True)
class Twin:
    user_id: int
    percent: float
    overlap: int


@dataclass
class MemberWrapped:
    notes: list[Note] = field(default_factory=list)
    average: float = 0.0
    by_type: Counter[str] = field(default_factory=Counter)
    top: list[Note] = field(default_factory=list)
    month: tuple[int, int] | None = None  # (mois, nombre de notes)
    generous: Gap | None = None
    severe: Gap | None = None
    twin: Twin | None = None


@dataclass(frozen=True)
class WorkStat:
    row: Any
    average: float
    count: int
    lowest: Note
    highest: Note


@dataclass
class ServerWrapped:
    count: int = 0
    average: float = 0.0
    by_type: Counter[str] = field(default_factory=Counter)
    raters: int = 0
    best: WorkStat | None = None
    divisive: WorkStat | None = None
    podium: list[tuple[int, int]] = field(default_factory=list)  # (membre, nombre de notes)


def _note_month(row: Any, year: int, *, imported: bool) -> int | None:
    """Mois de la note si elle compte pour l'année, sinon None."""
    if imported:
        try:
            seen = date.fromisoformat(experienced_from_row(row))
        except ValueError:  # pas de date, ou « en cours »
            return None
        return seen.month if seen.year == year else None
    created = datetime.fromtimestamp(int(row["created_at"]), PARIS_TZ)
    return created.month if created.year == year else None


def year_notes(rows: Iterable[Any], year: int) -> list[Note]:
    rows = list(rows)
    batches = Counter((int(row["user_id"]), int(row["created_at"])) for row in rows)
    notes: list[Note] = []
    for row in rows:
        user_id = int(row["user_id"])
        imported = batches[(user_id, int(row["created_at"]))] >= IMPORT_BATCH
        month = _note_month(row, year, imported=imported)
        if month is not None:
            notes.append(Note(user_id, int(row["media_id"]), float(row["rating"]), month, row))
    return notes


def _types(notes: list[Note]) -> Counter[str]:
    return Counter(note.row["media_type"] for note in notes)


def _find_twin(mine: list[Note], others: list[Note]) -> Twin | None:
    ratings = {note.media_id: note.rating for note in mine}
    pairs: dict[int, list[tuple[float, float]]] = {}
    for note in others:
        if note.media_id in ratings:
            pairs.setdefault(note.user_id, []).append((ratings[note.media_id], note.rating))
    twins = [
        Twin(user_id, agreement_percent(shared), len(shared))
        for user_id, shared in pairs.items()
        if len(shared) >= MIN_AFFINITY_OVERLAP
    ]
    return max(twins, key=lambda twin: (twin.percent, twin.overlap), default=None)


def member_wrapped(rows: Iterable[Any], year: int, user_id: int) -> MemberWrapped:
    """`rows` : toutes les critiques du membre et des membres du serveur."""
    rows = list(rows)
    notes = year_notes(rows, year)
    mine = [note for note in notes if note.user_id == user_id]
    if not mine:
        return MemberWrapped()

    # Comparaison aux notes des autres, de n'importe quelle année : seule la sienne date de l'année.
    theirs: dict[int, list[float]] = {}
    for row in rows:
        if int(row["user_id"]) != user_id:
            theirs.setdefault(int(row["media_id"]), []).append(float(row["rating"]))
    gaps = [Gap(note, fmean(theirs[note.media_id])) for note in mine if note.media_id in theirs]
    generous = max(gaps, key=lambda gap: gap.note.rating - gap.others, default=None)
    severe = min(gaps, key=lambda gap: gap.note.rating - gap.others, default=None)

    months = Counter(note.month for note in mine)
    return MemberWrapped(
        notes=mine,
        average=fmean(note.rating for note in mine),
        by_type=_types(mine),
        top=sorted(mine, key=lambda note: (-note.rating, -int(note.row["updated_at"] or 0)))[:TOP_SIZE],
        month=max(months.items(), key=lambda item: (item[1], item[0])),
        generous=generous if generous and generous.note.rating - generous.others >= MIN_GAP else None,
        severe=severe if severe and severe.others - severe.note.rating >= MIN_GAP else None,
        twin=_find_twin(mine, [note for note in notes if note.user_id != user_id]),
    )


def server_wrapped(rows: Iterable[Any], year: int) -> ServerWrapped:
    """`rows` : les critiques des membres présents sur le serveur."""
    notes = year_notes(rows, year)
    if not notes:
        return ServerWrapped()

    by_work: dict[int, list[Note]] = {}
    for note in notes:
        by_work.setdefault(note.media_id, []).append(note)
    works = [
        (
            WorkStat(
                row=shared[0].row,
                average=fmean(note.rating for note in shared),
                count=len(shared),
                lowest=min(shared, key=lambda note: note.rating),
                highest=max(shared, key=lambda note: note.rating),
            ),
            pstdev(note.rating for note in shared),
        )
        for shared in by_work.values()
        if len(shared) >= 2
    ]
    # Trois avis pour élire la meilleure ; à défaut (petit serveur), deux.
    solid = [work for work, _spread in works if work.count >= 3] or [work for work, _spread in works]
    split = [
        (work, spread) for work, spread in works
        if work.highest.rating - work.lowest.rating >= MIN_SPLIT
    ]
    members = Counter(note.user_id for note in notes)
    return ServerWrapped(
        count=len(notes),
        average=fmean(note.rating for note in notes),
        by_type=_types(notes),
        raters=len(members),
        best=max(solid, key=lambda work: (work.average, work.count), default=None),
        divisive=max(split, key=lambda item: (item[1], item[0].count), default=(None, 0.0))[0],
        podium=members.most_common(PODIUM_SIZE),
    )
