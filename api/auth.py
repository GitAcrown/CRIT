"""Contrôle d'accès de l'API.

Chaque client présente `Authorization: Bearer <jeton>`. La base ne garde que l'empreinte
SHA-256 du jeton : une fuite de la base ne donne aucun accès.

  · clé de service (user_id NULL) : le bot, accès à tout ;
  · jeton de membre : ses propres données, celles des membres avec qui il partage un serveur,
    et les vues des serveurs où il est présent.

Plus tard, la session du site (connexion Discord ou autre) donnera le même `Acces`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core import Carnet, Database
from core.acces import PREFIXE_JETON, Permission, empreinte, permissions_effectives

_bearer = HTTPBearer(auto_error=False, description="Jeton CRIT (clé de service ou jeton de membre)")
_TRACE_TOUTES = 300  # `last_used_at` n'est réécrit qu'une fois par tranche de 5 min


@dataclass(frozen=True)
class Acces:
    jeton_id: int
    user_id: int | None
    permissions: str | None

    @property
    def service(self) -> bool:
        return self.user_id is None

    @property
    def web(self) -> bool:
        # Marque interne OAuth, absente des permissions demandables par appairage.
        return not self.service and "session:web" in (self.permissions or "").split()

    def exiger(self, permission: Permission) -> None:
        if permission == "reviews:write" and self.service:
            raise HTTPException(403, "Un jeton de membre est requis pour noter.")
        if permission not in permissions_effectives(self.permissions):
            raise HTTPException(403, f"Permission requise : {permission}.")

    async def peut_voir_membre(self, carnet: Carnet, user_id: int) -> bool:
        if self.service or self.user_id == user_id:
            return True
        return await carnet.share_a_guild(self.user_id, user_id)  # type: ignore[arg-type]

    async def peut_voir_serveur(self, carnet: Carnet, guild_id: int) -> bool:
        return self.service or await carnet.is_member(guild_id, self.user_id)  # type: ignore[arg-type]


_traces: dict[int, float] = {}


async def acces(request: Request) -> Acces:
    """Dépendance FastAPI : le porteur du jeton, ou 401."""
    creds: HTTPAuthorizationCredentials | None = await _bearer(request)
    if creds is None or not creds.credentials.startswith(PREFIXE_JETON):
        raise HTTPException(401, "Jeton manquant ou mal formé.", headers={"WWW-Authenticate": "Bearer"})
    db: Database = request.app.state.db
    row = await db.fetchone(
        "SELECT id, user_id, permissions FROM api_tokens WHERE token_hash=? AND revoked_at IS NULL",
        empreinte(creds.credentials),
    )
    if row is None:
        raise HTTPException(401, "Jeton inconnu ou révoqué.", headers={"WWW-Authenticate": "Bearer"})
    jeton_id = int(row["id"])
    maintenant = time.time()
    if maintenant - _traces.get(jeton_id, 0) > _TRACE_TOUTES:
        _traces[jeton_id] = maintenant
        await db.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", int(maintenant), jeton_id)
    return Acces(jeton_id, int(row["user_id"]) if row["user_id"] is not None else None, row["permissions"])
