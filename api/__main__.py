"""`python -m api` lance l'API ; `python -m api jeton …` gère les jetons d'accès.

  python -m api                                  serveur (CRIT_API_HOTE:CRIT_API_PORT, 127.0.0.1:8810)
  python -m api jeton creer --service bot        clé de service (accès complet)
  python -m api jeton creer --membre ID Iocast   jeton d'un membre
  python -m api jeton lister
  python -m api jeton revoquer ID

Lit `.env` à la racine du dépôt (CRIT_BASE, CRIT_API_HOTE, CRIT_API_PORT).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time

from dotenv import load_dotenv

from core import Database
from core.db import RACINE

from core.acces import creer_jeton


def _date(stamp: int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "—"


async def _jetons(args: argparse.Namespace) -> None:
    db = await Database.ouvrir()
    try:
        if args.action == "creer":
            if (args.service is None) == (args.membre is None):
                raise SystemExit("Précisez --service NOM ou --membre ID.")
            label = args.service if args.service is not None else (args.nom or "jeton de membre")
            jeton_id, jeton = await creer_jeton(db, user_id=args.membre, label=label)
            print(f"Jeton n°{jeton_id} ({label}) — à copier maintenant, il ne sera plus affiché :\n{jeton}")
        elif args.action == "lister":
            for r in await db.fetchall("SELECT * FROM api_tokens ORDER BY id"):
                qui = f"membre {r['user_id']}" if r["user_id"] is not None else "service"
                etat = f"révoqué le {_date(r['revoked_at'])}" if r["revoked_at"] else f"utilisé {_date(r['last_used_at'])}"
                print(f"{r['id']:>3}  {qui:<28} {r['label']:<20} créé {_date(r['created_at'])}  {etat}")
        elif args.action == "revoquer":
            n = await db.fetchone("SELECT 1 FROM api_tokens WHERE id=? AND revoked_at IS NULL", args.id)
            if n is None:
                raise SystemExit("Aucun jeton actif avec ce numéro.")
            await db.execute("UPDATE api_tokens SET revoked_at=? WHERE id=?", int(time.time()), args.id)
            print(f"Jeton n°{args.id} révoqué.")
    finally:
        await db.close()


def main() -> None:
    load_dotenv(RACINE / ".env")
    parser = argparse.ArgumentParser(prog="python -m api")
    sous = parser.add_subparsers(dest="commande")
    jeton = sous.add_parser("jeton", help="gérer les jetons d'accès")
    actions = jeton.add_subparsers(dest="action", required=True)
    creer = actions.add_parser("creer")
    creer.add_argument("--service", metavar="NOM", help="clé de service (accès complet), ex. bot")
    creer.add_argument("--membre", type=int, metavar="ID", help="identifiant Discord du membre")
    creer.add_argument("nom", nargs="?", help="libellé du jeton de membre, ex. Iocast")
    actions.add_parser("lister")
    revoquer = actions.add_parser("revoquer")
    revoquer.add_argument("id", type=int)
    args = parser.parse_args()

    if args.commande == "jeton":
        asyncio.run(_jetons(args))
        return

    import uvicorn

    uvicorn.run(
        "api.app:app",
        host=os.environ.get("CRIT_API_HOTE", "127.0.0.1"),
        port=int(os.environ.get("CRIT_API_PORT", "8810")),
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        access_log=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
