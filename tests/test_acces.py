"""Comptes, appairage par code et gestion des jetons."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

import api.app
from core import Database
from core import acces as acces_

from .test_api import ALICE, BOB, client  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def _sans_limite_ip():
    api.app._demandes_par_ip.clear()


def _decider(client, code: str, user_id: int, accepter: bool) -> str:
    """Ce que fait le bouton Autoriser / Refuser du bot."""
    async def essai() -> str:
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            demande = await acces_.demande_par_code(db, code)
            assert demande is not None
            return await acces_.decider(db, int(demande["id"]), user_id, accepter)
        finally:
            await db.close()
    return asyncio.run(essai())


def test_appairage_accepte(client):
    r = client.post("/api/v1/appairage", json={"client": "Iocast · PC salon"})
    assert r.status_code == 201
    demande = r.json()
    assert len(demande["code"]) == 7 and demande["code"][3] == "-" and not demande["message_prive"]
    secret = {"code_appareil": demande["code_appareil"]}

    assert client.post("/api/v1/appairage/jeton", json=secret).json() == {
        "etat": "en_attente", "jeton": None, "membre": None,
    }
    assert _decider(client, demande["code"].lower().replace("-", " "), ALICE, True) == "approved"

    reponse = client.post("/api/v1/appairage/jeton", json=secret).json()
    assert reponse["etat"] == "accepte" and reponse["jeton"].startswith("crit_")
    assert reponse["membre"]["nom"] == "Alice"
    assert client.post("/api/v1/appairage/jeton", json=secret).status_code == 404  # remis une seule fois

    entete = {"Authorization": f"Bearer {reponse['jeton']}"}
    moi = client.get("/api/v1/moi", headers=entete).json()
    assert moi["membre"]["id"] == str(ALICE)
    jetons = client.get("/api/v1/moi/jetons", headers=entete).json()
    assert [(j["nom"], j["actuel"]) for j in jetons] == [("Iocast · PC salon", True), ("Iocast", False)]

    assert client.delete(f"/api/v1/moi/jetons/{jetons[0]['id']}", headers=entete).status_code == 204
    assert client.get("/api/v1/moi", headers=entete).status_code == 401


def test_appairage_refuse_et_expire(client):
    refusee = client.post("/api/v1/appairage", json={"client": "Intrus"}).json()
    assert _decider(client, refusee["code"], BOB, False) == "denied"
    assert client.post("/api/v1/appairage/jeton", json={"code_appareil": refusee["code_appareil"]}).status_code == 403

    expiree = client.post("/api/v1/appairage", json={"client": "Lent"}).json()
    conn = sqlite3.connect(client.app.state.db.chemin)
    conn.execute("UPDATE api_pairings SET expires_at=1 WHERE user_code=?", (expiree["code"],))
    conn.commit()
    conn.close()
    assert client.post("/api/v1/appairage/jeton", json={"code_appareil": expiree["code_appareil"]}).status_code == 410
    assert client.post("/api/v1/appairage/jeton", json={"code_appareil": "x" * 43}).status_code == 404


def test_appairage_vers_un_membre(client):
    conn = sqlite3.connect(client.app.state.db.chemin)
    conn.execute("INSERT INTO identities VALUES ('discord', ?, ?, 0)", (str(ALICE), ALICE))
    conn.commit()
    conn.close()
    r = client.post("/api/v1/appairage", json={"client": "Iocast", "membre": str(ALICE)})
    assert r.status_code == 201 and r.json()["message_prive"]
    code = r.json()["code"]
    assert _decider(client, code, BOB, True) == "autre_membre"  # Bob ne peut pas accepter pour Alice

    async def a_notifier() -> list[int]:
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            return [int(d["requested_user_id"]) for d in await acces_.demandes_a_notifier(db)]
        finally:
            await db.close()

    assert asyncio.run(a_notifier()) == [ALICE]
    assert _decider(client, code, ALICE, True) == "approved"

    assert client.post("/api/v1/appairage", json={"client": "Iocast", "membre": str(ALICE)}).status_code == 429
    assert client.post("/api/v1/appairage", json={"client": "Iocast", "membre": "999999999999999999"}).status_code == 404
    assert client.post("/api/v1/appairage", json={"client": "Iocast", "membre": "abc"}).status_code == 422


def test_limite_par_adresse(client):
    for _ in range(5):
        assert client.post("/api/v1/appairage", json={"client": "Iocast"}).status_code == 201
    assert client.post("/api/v1/appairage", json={"client": "Iocast"}).status_code == 429


def test_identites_et_comptes(client):
    entete = {"Authorization": f"Bearer {client.jetons['alice']}"}
    assert client.get("/api/v1/moi", headers=entete).json()["identites"] == []  # base de test : rien de lié

    async def essai() -> None:
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            assert await acces_.compte_discord(db, ALICE) == ALICE  # crée le lien
            assert await acces_.compte_de(db, "discord", str(ALICE)) == ALICE
            assert await acces_.discord_de(db, ALICE) == ALICE
            await acces_.lier_identite(db, "google", "abc", ALICE)
            assert await acces_.compte_de(db, "google", "abc") == ALICE
            assert await acces_.nouveau_compte_interne(db) == ALICE + 1  # ids de test petits : vus comme internes
            for i in range(12):
                await acces_.creer_jeton(db, user_id=BOB, label=f"appareil {i}")
            assert len(await acces_.jetons_de(db, BOB)) == acces_.JETONS_PAR_COMPTE
        finally:
            await db.close()

    asyncio.run(essai())
    identites = client.get("/api/v1/moi", headers=entete).json()["identites"]
    assert [(i["fournisseur"], i["identifiant"]) for i in identites] == [("discord", str(ALICE)), ("google", "abc")]
