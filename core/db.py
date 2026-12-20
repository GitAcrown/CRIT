"""Connexion asynchrone à la base du carnet (aiosqlite), partagée par le bot et l'API.

Une connexion par processus. Les écritures suivent le mode implicite de sqlite3 : une
transaction s'ouvre à la première écriture et se termine au `commit()` (ou à l'appel
avec `commit=True`, le défaut). Pour grouper plusieurs écritures, `transaction()`.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Sequence

import aiosqlite

from .schema import preparer

RACINE = Path(__file__).resolve().parent.parent
CHEMIN_PAR_DEFAUT = RACINE / "data" / "carnet.db"


def chemin_base() -> Path:
    """`CRIT_BASE` (variable d'environnement) ou `data/carnet.db` à la racine du dépôt."""
    brut = os.environ.get("CRIT_BASE", "").strip()
    return Path(brut).expanduser().resolve() if brut else CHEMIN_PAR_DEFAUT


class Database:
    def __init__(self, chemin: Path, conn: aiosqlite.Connection):
        self.chemin = chemin
        self._conn = conn
        self._verrou = asyncio.Lock()

    @classmethod
    async def ouvrir(cls, chemin: Path | None = None) -> "Database":
        chemin = chemin or chemin_base()
        await asyncio.to_thread(preparer, chemin)
        conn = await aiosqlite.connect(chemin, timeout=10)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=10000")
        await conn.execute("PRAGMA synchronous=NORMAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        return cls(chemin, conn)

    async def close(self) -> None:
        await self._conn.close()

    # --- requêtes -----------------------------------------------------------------------

    async def execute(self, query: str, *args: Any, commit: bool = True) -> int:
        """Exécute une écriture ; renvoie `lastrowid`."""
        cursor = await self._conn.execute(query, args)
        rowid = cursor.lastrowid or 0
        await cursor.close()
        if commit:
            await self._conn.commit()
        return rowid

    async def modifier(self, query: str, *args: Any) -> int:
        """Exécute et valide une écriture, puis renvoie le nombre de lignes modifiées."""
        async with self._conn.execute(query, args) as cursor:
            nombre = cursor.rowcount
        await self._conn.commit()
        return nombre

    async def executemany(self, query: str, args: Iterable[Sequence[Any]], *, commit: bool = True) -> None:
        await self._conn.executemany(query, args)
        if commit:
            await self._conn.commit()

    async def fetchone(self, query: str, *args: Any) -> aiosqlite.Row | None:
        async with self._conn.execute(query, args) as cursor:
            return await cursor.fetchone()

    async def fetchall(self, query: str, *args: Any) -> list[aiosqlite.Row]:
        async with self._conn.execute(query, args) as cursor:
            return list(await cursor.fetchall())

    async def commit(self) -> None:
        await self._conn.commit()

    async def rollback(self) -> None:
        await self._conn.rollback()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator["Database"]:
        """Tout ou rien : les écritures du bloc (avec `commit=False`) sont validées ensemble."""
        async with self._verrou:
            try:
                yield self
            except BaseException:
                await self._conn.rollback()
                raise
            await self._conn.commit()

    async def version(self) -> int:
        row = await self.fetchone("PRAGMA user_version")
        return int(row[0]) if row else 0
