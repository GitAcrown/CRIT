"""Connexion web Discord par code OAuth2 et PKCE, sur une seule instance."""
import base64
import hashlib
import os
import re
import secrets
import time
from urllib.parse import urlencode

import aiohttp
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from core import acces

router = APIRouter(prefix="/auth/discord", include_in_schema=False)
ETAT = "__Host-critEtat"
RETOUR = "__Host-critRetour"
demandes: dict[str, tuple[float, str]] = {}
retours: dict[str, tuple[float, int]] = {}
entetes = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def configuration(request: Request):
    origine = os.getenv("CRIT_URL", "https://crit.eigenwe.lt").rstrip("/")
    client = os.getenv("DISCORD_CLIENT_ID") or os.getenv("APP_ID", "")
    if not client or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(:[0-9]+)?", origine):
        raise HTTPException(503, "Connexion Discord non configurée.")
    if origine != "https://" + request.headers.get("host", ""):
        raise HTTPException(403, "Adresse du site incorrecte.")
    if request.method == "POST" and request.headers.get("origin") != origine:
        raise HTTPException(403, "Origine incorrecte.")
    maintenant = time.monotonic()
    for table in (demandes, retours):
        for cle, (fin, _) in list(table.items()):
            if fin <= maintenant:
                del table[cle]
    return client, origine + "/auth/discord/callback"


@router.post("/debut")
async def debut(request: Request):
    client, rappel = configuration(request)
    if len(demandes) >= 500:
        raise HTTPException(429, "Trop de connexions en cours.")
    etat = secrets.token_urlsafe(32)
    verif = secrets.token_urlsafe(32)
    empreinte = hashlib.sha256(verif.encode()).digest()
    demandes[etat] = (time.monotonic() + 300, verif)
    params = urlencode(dict(client_id=client, redirect_uri=rappel, response_type="code",
                            scope="identify", state=etat, code_challenge_method="S256",
                            code_challenge=base64.urlsafe_b64encode(empreinte).decode().rstrip("=")))
    rep = JSONResponse({"url": "https://discord.com/oauth2/authorize?" + params}, headers=entetes)
    rep.set_cookie(ETAT, etat, max_age=300, secure=True, httponly=True)
    return rep


async def identite(client, rappel, code, verif):
    donnees = dict(client_id=client, redirect_uri=rappel, code=code,
                   grant_type="authorization_code", code_verifier=verif)
    if secret := os.getenv("DISCORD_CLIENT_SECRET"):
        donnees["client_secret"] = secret
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), raise_for_status=True) as http:
        async with http.post("https://discord.com/api/oauth2/token", data=donnees) as rep:
            token = (await rep.json())["access_token"]
        async with http.get("https://discord.com/api/v10/users/@me",
                            headers={"Authorization": "Bearer " + token}) as rep:
            uid = (await rep.json())["id"]
            if not re.fullmatch(r"[0-9]{15,19}", uid) or int(uid) >= 2**63:
                raise ValueError
            return int(uid)


@router.get("/callback")
async def callback(request: Request, state: str = "", code: str = ""):
    client, rappel = configuration(request)
    demande = demandes.pop(state, None) if state and state == request.cookies.get(ETAT) else None
    if not demande or not code:
        return RedirectResponse("/?discord=annule", 303, headers=entetes)
    try:
        uid = await identite(client, rappel, code, demande[1])
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
        return RedirectResponse("/?discord=erreur", 303, headers=entetes)
    cle = secrets.token_urlsafe(32)
    retours[cle] = (time.monotonic() + 60, uid)
    rep = RedirectResponse("/?discord=ok", 303, headers=entetes)
    rep.delete_cookie(ETAT, secure=True, httponly=True)
    rep.set_cookie(RETOUR, cle, max_age=60, secure=True, httponly=True)
    return rep


@router.post("/fin")
async def fin(request: Request):
    configuration(request)
    retour = retours.pop(request.cookies.get(RETOUR, ""), None)
    if not retour:
        raise HTTPException(400, "Connexion expirée. Recommence depuis CRIT.")
    db = request.app.state.db
    membre = await acces.compte_discord(db, retour[1])
    _, jeton = await acces.creer_jeton(db, user_id=membre, label="CRIT Web",
                                      permissions=" ".join((*acces.LECTURE, "reviews:write", "session:web")))
    rep = JSONResponse({"jeton": jeton}, headers=entetes)
    rep.delete_cookie(RETOUR, secure=True, httponly=True)
    return rep
