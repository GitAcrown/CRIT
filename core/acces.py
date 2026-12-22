"""Comptes, jetons d'accès et appairage des applications, sans Discord.

Appairage (sur le modèle des télés connectées) :
  1. l'application demande l'accès : elle reçoit un code secret (le sien) et un code court
     (`K7F-2QX`) qu'elle affiche ;
  2. le membre approuve le code court avec son compte : par le bot aujourd'hui (commande
     /appairer, ou message privé si l'application a donné son identifiant), par le site demain ;
  3. l'application interroge l'API avec son code secret et retire son jeton, une seule fois.

Le jeton n'existe en clair qu'à ce moment-là ; la base n'en garde que l'empreinte.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal, get_args

from .db import Database
from .schema import DISCORD_MIN

# Le site : le nom de ses jetons, repris par les annonces, et son adresse.
NOM_SITE = "CRIT Web"


def url_site() -> str:
    return os.getenv("CRIT_URL", "https://crit.eigenwe.lt").rstrip("/")


PREFIXE_JETON = "crit_"
DUREE_DEMANDE = 600           # une demande d'accès vaut 10 minutes
INTERVALLE_INTERROGATION = 3  # secondes conseillées entre deux interrogations de l'application
DEMANDES_EN_ATTENTE_MAX = 30  # au-delà, plus de nouvelle demande (protection contre l'abus)
ENTRE_DEMANDES_CIBLEES = 60   # une demande par minute au plus vers un même membre
JETONS_PAR_COMPTE = 10
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sans 0/O, 1/I/L : lisible et dictable


Permission = Literal[
    "profile:read", "catalogue:read", "reviews:read", "signets:read",
    "servers:read", "lists:read", "reviews:write",
]
LIBELLES_PERMISSIONS = {
    "profile:read": "Lire les profils et les informations du compte",
    "catalogue:read": "Rechercher et consulter les œuvres",
    "reviews:read": "Lire tes notes et celles des membres de tes serveurs",
    "signets:read": "Lire tes signets et ceux des membres de tes serveurs",
    "servers:read": "Lire les catalogues, moyennes et critiques de tes serveurs",
    "lists:read": "Lire les listes de tes serveurs",
    "reviews:write": "Créer et modifier tes propres notes sur 10, et les annoncer comme sur Discord",
}
LECTURE = tuple(p for p in get_args(Permission) if p != "reviews:write")


def permissions_effectives(valeur: str | None) -> list[Permission]:
    return list(LECTURE) if valeur is None else [p for p in valeur.split() if p != "session:web"]


def empreinte(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def normaliser_code(brut: str) -> str:
    """`k7f2qx`, `K7F 2QX` ou `K7F-2QX` → `K7F-2QX`."""
    lettres = "".join(c for c in brut.upper() if c.isalnum())
    return f"{lettres[:3]}-{lettres[3:]}" if len(lettres) == 6 else brut.strip().upper()


def _code_court() -> str:
    lettres = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return f"{lettres[:3]}-{lettres[3:]}"


# ---------------------------------------------------------------------------------------
# Identités (moyens de connexion) → comptes
# ---------------------------------------------------------------------------------------

async def compte_de(db: Database, fournisseur: str, sujet: str) -> int | None:
    row = await db.fetchone("SELECT user_id FROM identities WHERE provider=? AND subject=?", fournisseur, str(sujet))
    return int(row["user_id"]) if row else None


async def lier_identite(db: Database, fournisseur: str, sujet: str, user_id: int, *, commit: bool = True) -> None:
    """Rattache un moyen de connexion à un compte (sans effet s'il l'est déjà)."""
    await db.execute(
        "INSERT OR IGNORE INTO identities (provider, subject, user_id, created_at) VALUES (?, ?, ?, ?)",
        fournisseur,
        str(sujet),
        user_id,
        int(time.time()),
        commit=commit,
    )


async def identites_de(db: Database, user_id: int) -> list[Any]:
    return await db.fetchall(
        "SELECT provider, subject, created_at FROM identities WHERE user_id=? ORDER BY created_at, provider", user_id
    )


async def discord_de(db: Database, user_id: int) -> int | None:
    """Identifiant Discord rattaché au compte, s'il y en a un."""
    row = await db.fetchone(
        "SELECT subject FROM identities WHERE provider='discord' AND user_id=? ORDER BY created_at LIMIT 1", user_id
    )
    return int(row["subject"]) if row else None


async def compte_discord(db: Database, discord_id: int) -> int:
    """Compte d'un membre Discord ; créé (identifiant = l'identifiant Discord) s'il n'existe pas."""
    user_id = await compte_de(db, "discord", str(discord_id))
    if user_id is None:
        await lier_identite(db, "discord", str(discord_id), int(discord_id))
        user_id = int(discord_id)
    return user_id


async def nouveau_compte_interne(db: Database) -> int:
    """Identifiant d'un compte créé sans Discord (pas encore utilisé : le site viendra)."""
    row = await db.fetchone("SELECT MAX(user_id) AS n FROM identities WHERE user_id < ?", DISCORD_MIN)
    return int(row["n"] or 0) + 1 if row else 1


# ---------------------------------------------------------------------------------------
# Jetons
# ---------------------------------------------------------------------------------------

async def creer_jeton(db: Database, *, user_id: int | None, label: str,
                      permissions: str | None = None, commit: bool = True) -> tuple[int, str]:
    """Crée un jeton et renvoie (id, jeton en clair) : il ne sera plus jamais affiché.

    Un compte garde ses JETONS_PAR_COMPTE jetons les plus récents ; les plus anciens sont révoqués.
    """
    jeton = PREFIXE_JETON + secrets.token_urlsafe(32)
    maintenant = int(time.time())
    jeton_id = await db.execute(
        "INSERT INTO api_tokens (token_hash, user_id, label, created_at, permissions) VALUES (?, ?, ?, ?, ?)",
        empreinte(jeton),
        user_id,
        label,
        maintenant,
        permissions,
        commit=False,
    )
    if user_id is not None:
        await db.execute(
            """UPDATE api_tokens SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL AND id NOT IN (
                   SELECT id FROM api_tokens WHERE user_id=? AND revoked_at IS NULL ORDER BY id DESC LIMIT ?)""",
            maintenant,
            user_id,
            user_id,
            JETONS_PAR_COMPTE,
            commit=False,
        )
    if commit:
        await db.commit()
    return jeton_id, jeton


async def jetons_de(db: Database, user_id: int) -> list[Any]:
    return await db.fetchall(
        """SELECT id, label, created_at, last_used_at, permissions FROM api_tokens
           WHERE user_id=? AND revoked_at IS NULL ORDER BY id DESC""",
        user_id,
    )


async def revoquer_jeton(db: Database, jeton_id: int, *, user_id: int | None) -> bool:
    """Révoque un jeton ; avec `user_id`, seulement s'il appartient à ce compte."""
    clause, args = ("AND user_id=?", [user_id]) if user_id is not None else ("", [])
    row = await db.fetchone(
        f"SELECT 1 FROM api_tokens WHERE id=? AND revoked_at IS NULL {clause}", jeton_id, *args
    )
    if row is None:
        return False
    await db.execute("UPDATE api_tokens SET revoked_at=? WHERE id=?", int(time.time()), jeton_id)
    return True


# ---------------------------------------------------------------------------------------
# Demandes d'accès (appairage)
# ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class NouvelleDemande:
    secret: str      # code de l'appareil, à garder par l'application
    code: str        # code court à approuver
    expire_le: int


class DemandeRefusee(Exception):
    """La demande ne peut pas être créée (trop de demandes, membre inconnu…)."""


async def _purger(db: Database) -> None:
    """Oublie les demandes expirées non abouties et les vieilles demandes closes."""
    maintenant = int(time.time())
    await db.execute(
        """DELETE FROM api_pairings
           WHERE (status IN ('pending', 'approved') AND expires_at < ?) OR created_at < ?""",
        maintenant,
        maintenant - 30 * 86400,
    )


async def demander_acces(
    db: Database, label: str, *, membre: int | None = None, permissions: tuple[Permission, ...] = LECTURE,
) -> NouvelleDemande:
    label = " ".join(label.split())[:60]
    if not label:
        raise DemandeRefusee("nom_manquant")
    await _purger(db)
    maintenant = int(time.time())
    row = await db.fetchone("SELECT COUNT(*) AS n FROM api_pairings WHERE status='pending'")
    if row and int(row["n"]) >= DEMANDES_EN_ATTENTE_MAX:
        raise DemandeRefusee("trop_de_demandes")
    cible = None
    if membre is not None:
        cible = await compte_de(db, "discord", str(membre))
        if cible is None:
            raise DemandeRefusee("membre_inconnu")
        recente = await db.fetchone(
            "SELECT 1 FROM api_pairings WHERE requested_user_id=? AND created_at > ?",
            cible,
            maintenant - ENTRE_DEMANDES_CIBLEES,
        )
        if recente is not None:
            raise DemandeRefusee("trop_tot")
    secret = secrets.token_urlsafe(32)
    for _ in range(5):
        code = _code_court()
        if await db.fetchone("SELECT 1 FROM api_pairings WHERE user_code=?", code) is None:
            break
    await db.execute(
        """INSERT INTO api_pairings (device_hash, user_code, label, requested_user_id, created_at, expires_at, permissions)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        empreinte(secret),
        code,
        label,
        cible,
        maintenant,
        maintenant + DUREE_DEMANDE,
        " ".join(dict.fromkeys(permissions)),
    )
    return NouvelleDemande(secret=secret, code=code, expire_le=maintenant + DUREE_DEMANDE)


async def demande_par_code(db: Database, code: str) -> Any | None:
    """Demande encore en attente et valable, par son code court."""
    return await db.fetchone(
        "SELECT * FROM api_pairings WHERE user_code=? AND status='pending' AND expires_at >= ?",
        normaliser_code(code),
        int(time.time()),
    )


async def demande_par_id(db: Database, demande_id: int) -> Any | None:
    return await db.fetchone("SELECT * FROM api_pairings WHERE id=?", demande_id)


async def decider(db: Database, demande_id: int, user_id: int, accepter: bool) -> str:
    """Le membre répond. Renvoie 'approved', 'denied', ou la raison du refus d'agir :
    'inconnue', 'expiree', 'deja_traitee', 'autre_membre' (demande adressée à quelqu'un d'autre)."""
    row = await demande_par_id(db, demande_id)
    if row is None:
        return "inconnue"
    if row["status"] != "pending":
        return "deja_traitee"
    if int(row["expires_at"]) < int(time.time()):
        return "expiree"
    if row["requested_user_id"] is not None and int(row["requested_user_id"]) != user_id:
        return "autre_membre"
    statut = "approved" if accepter else "denied"
    await db.execute(
        "UPDATE api_pairings SET status=?, user_id=?, decided_at=? WHERE id=? AND status='pending'",
        statut,
        user_id,
        int(time.time()),
        demande_id,
    )
    return statut


async def retirer_jeton(db: Database, secret: str) -> tuple[str, Any | None, str | None]:
    """L'application vient chercher la réponse. Renvoie (état, demande, jeton) :
    'pending' | 'denied' | 'expired' | 'unknown' sans jeton, ou 'delivered' avec le jeton (une seule fois)."""
    row = await db.fetchone("SELECT * FROM api_pairings WHERE device_hash=?", empreinte(secret))
    if row is None:
        return "unknown", None, None
    statut = str(row["status"])
    if statut == "delivered":
        return "unknown", row, None  # déjà remis : un second retrait est suspect
    if statut == "denied":
        return "denied", row, None
    if int(row["expires_at"]) < int(time.time()):
        return "expired", row, None
    if statut == "pending":
        return "pending", row, None
    async with db.transaction():
        # Relue sous verrou : deux interrogations simultanées ne créent pas deux jetons.
        courant = await db.fetchone("SELECT status FROM api_pairings WHERE id=?", int(row["id"]))
        if courant is None or courant["status"] != "approved":
            return "unknown", row, None
        jeton_id, jeton = await creer_jeton(
            db, user_id=int(row["user_id"]), label=str(row["label"]), permissions=row["permissions"], commit=False,
        )
        await db.execute(
            "UPDATE api_pairings SET status='delivered', token_id=? WHERE id=? AND status='approved'",
            jeton_id,
            int(row["id"]),
            commit=False,
        )
    return "delivered", row, jeton


async def demandes_a_notifier(db: Database) -> list[Any]:
    """Demandes adressées à un membre, pas encore signalées par message privé."""
    return await db.fetchall(
        """SELECT * FROM api_pairings
           WHERE status='pending' AND notified=0 AND requested_user_id IS NOT NULL AND expires_at >= ?""",
        int(time.time()),
    )


async def marquer_notifiee(db: Database, demande_id: int) -> None:
    await db.execute("UPDATE api_pairings SET notified=1 WHERE id=?", demande_id)
