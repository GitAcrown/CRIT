"""Comptes, appairage par code et gestion des jetons."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

import api.app
from core import Carnet, Database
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
    assert [(j["nom"], j["actuel"]) for j in jetons] == [("Iocast · PC salon", True)]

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


def test_permissions_et_notation_personnelle(client):
    api = "/api/v1"
    note = f"{api}/moi/notes/1"
    alice = {"Authorization": f"Bearer {client.jetons['alice']}"}
    service = {"Authorization": f"Bearer {client.jetons['service']}"}
    assert client.put(note, json={"note": 8}).status_code == 401
    for entete in (alice, service):
        assert client.put(note, headers=entete, json={"note": 8}).status_code == 403
    assert client.post(f"{api}/appairage", json={"client": "Test", "permissions": ["admin"]}).status_code == 422

    permissions = ["profile:read", "reviews:read", "reviews:write"]
    demande = client.post(f"{api}/appairage", json={"client": "IOCAST", "permissions": permissions}).json()
    assert demande["permissions"] == permissions
    assert _decider(client, demande["code"], ALICE, True) == "approved"
    retrait = client.post(f"{api}/appairage/jeton", json={"code_appareil": demande["code_appareil"]}).json()
    entete = {"Authorization": f"Bearer {retrait['jeton']}"}
    assert client.get(f"{api}/moi", headers=entete).json()["permissions"] == permissions
    assert client.get(f"{api}/oeuvres/1", headers=entete).status_code == 403
    assert client.get(f"{api}/membres/{BOB}/signets", headers=entete).status_code == 403
    assert client.get(f"{api}/serveurs/111/catalogue", headers=entete).status_code == 403

    def lire_note(membre, media_id):
        return client.get(f"{api}/membres/{membre}/notes/{media_id}", headers=entete).json()

    avant = lire_note(ALICE, 1)
    autre = lire_note(BOB, 1)
    for charge in ({"note": 8, "user_id": BOB}, {"note": 11}, {"note": True}, {"note": "8"}):
        assert client.put(note, headers=entete, json=charge).status_code == 422
    assert lire_note(ALICE, 1) == avant
    assert client.put(f"{api}/moi/notes/999", headers=entete, json={"note": 8}).status_code == 404
    assert client.put(note, headers=entete, json={"note": 7}).status_code == 204
    apres = lire_note(ALICE, 1)
    assert apres["note"] == 7
    for champ in ("commentaire", "vu_le", "spoiler", "creee_le"):
        assert apres[champ] == avant[champ]
    assert lire_note(BOB, 1) == autre
    assert client.put(note, headers=entete, json={"note": 7}).status_code == 204
    assert lire_note(ALICE, 1) == apres

    nouvelle = f"{api}/moi/notes/3"
    assert client.put(nouvelle, headers=entete, json={"note": 0}).status_code == 204
    assert lire_note(ALICE, 3)["note"] == 0

    # Annonces : seulement sur demande, et seulement si la note change.
    assert client.put(note, headers=entete, json={"note": 7, "annoncer": "oui"}).status_code == 422
    assert client.put(note, headers=entete, json={"note": 7, "annoncer": True}).status_code == 204
    assert client.put(note, headers=entete, json={"note": 5, "annoncer": True}).status_code == 204
    assert client.put(f"{api}/moi/notes/2", headers=entete, json={"note": 4, "annoncer": True}).status_code == 204

    def annonces():
        conn = sqlite3.connect(client.app.state.db.chemin)
        try:
            return conn.execute(
                "SELECT user_id, media_id, client, updated FROM review_announces ORDER BY id"
            ).fetchall()
        finally:
            conn.close()

    assert annonces() == [(ALICE, 1, "IOCAST", 1), (ALICE, 2, "IOCAST", 1)]

    async def prendre():
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            return [(int(r["media_id"]), r["client"]) for r in await Carnet(db).take_review_announces()]
        finally:
            await db.close()

    assert asyncio.run(prendre()) == [(1, "IOCAST"), (2, "IOCAST")]
    assert asyncio.run(prendre()) == []

    autres_jetons = client.get(f"{api}/moi/jetons", headers=alice).json()
    ancien = next(j["id"] for j in autres_jetons if j["actuel"])
    assert client.delete(f"{api}/moi/jetons/{ancien}", headers=entete).status_code == 404
    jeton = client.get(f"{api}/moi/jetons", headers=entete).json()[0]["id"]
    assert client.delete(f"{api}/moi/jetons/{jeton}", headers=entete).status_code == 204
    assert client.put(note, headers=entete, json={"note": 1}).status_code == 401


def test_ajouter_une_oeuvre_tmdb_pour_la_noter(client):
    from cogs.reviews.providers import MediaHit

    class FauxTmdb:
        available = True
        appels = 0

        async def lookup(self, ident, kind):
            FauxTmdb.appels += 1
            if ident != "550":
                return []
            return [MediaHit("tmdb", "550", kind, "Fight Club", "David Fincher", 1999, genres=["Drame"])]

        async def enrich(self, hit):
            hit.extra = {"runtime": 139}
            return hit

    client.app.state.tmdb = FauxTmdb()
    api = "/api/v1"
    route = f"{api}/oeuvres/tmdb"
    lecture = {"Authorization": f"Bearer {client.jetons['alice']}"}  # jeton sans reviews:write
    assert client.post(route, headers=lecture, json={"type": "movie", "id": "550"}).status_code == 403

    demande = client.post(f"{api}/appairage", json={
        "client": "IOCAST", "permissions": ["profile:read", "catalogue:read", "reviews:write"]}).json()
    assert _decider(client, demande["code"], ALICE, True) == "approved"
    jeton = client.post(f"{api}/appairage/jeton", json={"code_appareil": demande["code_appareil"]}).json()["jeton"]
    entete = {"Authorization": f"Bearer {jeton}"}

    for charge in ({"type": "game", "id": "550"}, {"type": "movie", "id": "abc"}, {"type": "movie", "id": "1", "x": 1}):
        assert client.post(route, headers=entete, json=charge).status_code == 422
    # Déjà au carnet : rendue telle quelle, sans appel à TMDB.
    assert client.post(route, headers=entete, json={"type": "movie", "id": "603"}).json()["id"] == 1
    assert FauxTmdb.appels == 0
    assert client.post(route, headers=entete, json={"type": "movie", "id": "999"}).status_code == 404
    cree = client.post(route, headers=entete, json={"type": "movie", "id": "550"}).json()
    assert (cree["titre"], cree["sous_titre"], cree["details"]) == ("Fight Club", "David Fincher", {"runtime": 139})
    assert client.post(route, headers=entete, json={"type": "movie", "id": "550"}).json()["id"] == cree["id"]
    assert client.put(f"{api}/moi/notes/{cree['id']}", headers=entete, json={"note": 9}).status_code == 204

    client.app.state.tmdb = type("Absent", (), {"available": False})()
    assert client.post(route, headers=entete, json={"type": "tv", "id": "1"}).status_code == 503


def test_noter_avec_date_commentaire_et_spoiler(client):
    api = "/api/v1"
    demande = client.post(f"{api}/appairage", json={
        "client": "IOCAST", "permissions": ["profile:read", "reviews:read", "reviews:write"]}).json()
    assert _decider(client, demande["code"], ALICE, True) == "approved"
    jeton = client.post(f"{api}/appairage/jeton", json={"code_appareil": demande["code_appareil"]}).json()["jeton"]
    entete = {"Authorization": f"Bearer {jeton}"}

    def lire(media_id):
        return client.get(f"{api}/membres/{ALICE}/notes/{media_id}", headers=entete).json()

    film, serie = f"{api}/moi/notes/1", f"{api}/moi/notes/2"
    for charge in ({"note": 8, "vu_le": "2026-13-01"}, {"note": 8, "vu_le": "3000-01-01"}, {"note": 8, "vu_le": "hier"},
                   {"note": 8, "commentaire": "x" * 281}, {"note": 8, "spoiler": "oui"}):
        assert client.put(film, headers=entete, json=charge).status_code == 422
    assert client.put(film, headers=entete, json={"note": 8, "vu_le": "en_cours"}).status_code == 422  # un film

    assert client.put(film, headers=entete, json={
        "note": 8, "vu_le": "2026-12-20", "commentaire": "  Toujours   aussi bien.  ", "spoiler": True}).status_code == 204
    note = lire(1)
    assert (note["note"], note["vu_le"], note["commentaire"], note["spoiler"]) == (8, "2026-12-20", "Toujours aussi bien.", True)
    # Champs absents : inchangés.
    assert client.put(film, headers=entete, json={"note": 9}).status_code == 204
    assert (lire(1)["commentaire"], lire(1)["vu_le"], lire(1)["spoiler"]) == ("Toujours aussi bien.", "2026-12-20", True)
    # Commentaire vide : effacé.
    assert client.put(film, headers=entete, json={"note": 9, "commentaire": "", "spoiler": False}).status_code == 204
    assert (lire(1)["commentaire"], lire(1)["spoiler"]) == ("", False)
    assert client.put(serie, headers=entete, json={"note": 7, "vu_le": "en_cours"}).status_code == 204
    assert lire(2)["en_cours"] is True

    # Un nouveau commentaire seul suffit à annoncer.
    conn = sqlite3.connect(client.app.state.db.chemin)
    avant = conn.execute("SELECT COUNT(*) FROM review_announces").fetchone()[0]
    assert client.put(film, headers=entete, json={"note": 9, "commentaire": "Revu.", "annoncer": True}).status_code == 204
    assert client.put(film, headers=entete, json={"note": 9, "commentaire": "Revu.", "annoncer": True}).status_code == 204
    assert conn.execute("SELECT COUNT(*) FROM review_announces").fetchone()[0] == avant + 1
    conn.close()


def test_noter_retire_des_signets(client):
    api = "/api/v1"
    demande = client.post(f"{api}/appairage", json={
        "client": "IOCAST", "permissions": ["profile:read", "reviews:write"]}).json()
    assert _decider(client, demande["code"], BOB, True) == "approved"
    jeton = client.post(f"{api}/appairage/jeton", json={"code_appareil": demande["code_appareil"]}).json()["jeton"]
    assert client.put(f"{api}/moi/notes/3", headers={"Authorization": f"Bearer {jeton}"}, json={"note": 6}).status_code == 204
    conn = sqlite3.connect(client.app.state.db.chemin)
    assert conn.execute("SELECT COUNT(*) FROM watchlist WHERE user_id=?", (BOB,)).fetchone()[0] == 0
    conn.close()
