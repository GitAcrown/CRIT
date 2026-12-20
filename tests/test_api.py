"""API : jetons, droits d'accès et contenu des réponses."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from core import Database
from core.schema import VERSION, preparer

G1, G2 = 111, 222
ALICE, BOB, CAROL = 1001, 1002, 1003  # Alice et Bob sur G1 ; Carol seule sur G2


@pytest.fixture()
def client(tmp_path, monkeypatch):
    chemin = tmp_path / "carnet.db"
    monkeypatch.setenv("CRIT_BASE", str(chemin))
    preparer(chemin)
    conn = sqlite3.connect(chemin)
    conn.executemany(
        """INSERT INTO media (id, source, source_id, media_type, title, subtitle, year, genres, extra_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "tmdb", "603", "movie", "Matrix", "Wachowski", 1999, "Action|Science-Fiction", '{"runtime": 136}'),
            (2, "tmdb", "1399", "tv", "Game of Thrones", "", 2011, "", "{}"),
            (3, "steam", "620", "game", "Portal 2", "Valve", 2011, "", "{}"),
        ],
    )
    conn.executemany(
        """INSERT INTO reviews (user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (ALICE, 1, 9, "Culte.", "2026-09-03", 0, 10, 10),
            (BOB, 1, 6, "Ça a vieilli.", "", 1, 20, 20),
            (ALICE, 2, 7, "", "ongoing", 0, 30, 30),
            (CAROL, 3, 10, "", "", 0, 40, 40),
        ],
    )
    conn.executemany(
        "INSERT INTO members (guild_id, user_id) VALUES (?, ?)", [(G1, ALICE), (G1, BOB), (G2, CAROL)]
    )
    conn.executemany(
        "INSERT INTO users (user_id, name, avatar_url, updated_at) VALUES (?, ?, ?, 0)",
        [(ALICE, "Alice", "https://cdn/a.png"), (BOB, "Bob", None)],
    )
    conn.execute("INSERT INTO watchlist (user_id, media_id, added_at) VALUES (?, 3, 50)", (BOB,))
    conn.execute("INSERT INTO favorites (user_id, slot, media_id) VALUES (?, 1, 1)", (ALICE,))
    conn.execute("INSERT INTO profiles (user_id, xp) VALUES (?, 1402)", (ALICE,))
    conn.execute(
        """INSERT INTO shared_lists (id, guild_id, owner_id, title, edit_mode, allowed_types, created_at)
           VALUES (1, ?, ?, 'À voir', 'public', 'movie,tv', 5)""",
        (G1, ALICE),
    )
    conn.execute("INSERT INTO shared_list_items (list_id, media_id, added_by, added_at) VALUES (1, 2, ?, 6)", (BOB,))
    conn.commit()
    conn.close()

    from api.app import app
    from core.acces import creer_jeton

    async def jetons() -> dict[str, str]:
        db = await Database.ouvrir(chemin)
        try:
            return {
                "service": (await creer_jeton(db, user_id=None, label="bot"))[1],
                "alice": (await creer_jeton(db, user_id=ALICE, label="Iocast"))[1],
                "carol": (await creer_jeton(db, user_id=CAROL, label="Iocast"))[1],
            }
        finally:
            await db.close()

    tokens = asyncio.run(jetons())
    with TestClient(app) as c:
        c.jetons = tokens  # type: ignore[attr-defined]
        yield c


def _h(client, qui: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {client.jetons[qui]}"}


def test_sante_sans_jeton(client):
    r = client.get("/api/v1/sante")
    assert r.status_code == 200 and r.json() == {"ok": True, "schema_base": VERSION}


def test_jeton_obligatoire(client):
    assert client.get("/api/v1/moi").status_code == 401
    assert client.get("/api/v1/moi", headers={"Authorization": "Bearer crit_faux"}).status_code == 401
    assert client.get("/api/v1/moi", headers={"Authorization": "Bearer autre"}).status_code == 401


def test_moi(client):
    assert client.get("/api/v1/moi", headers=_h(client, "service")).json() == {
        "type": "service", "membre": None, "serveurs": [], "identites": [], "noms_serveurs": {},
        "permissions": ["profile:read", "catalogue:read", "reviews:read", "signets:read", "servers:read", "lists:read"],
    }
    moi = client.get("/api/v1/moi", headers=_h(client, "alice")).json()
    assert moi["membre"] == {"id": str(ALICE), "nom": "Alice", "avatar": "https://cdn/a.png"}
    assert moi["serveurs"] == [str(G1)]


def test_droits_des_membres(client):
    alice = _h(client, "alice")
    assert client.get(f"/api/v1/membres/{BOB}/notes", headers=alice).status_code == 200  # même serveur
    assert client.get(f"/api/v1/membres/{CAROL}/notes", headers=alice).status_code == 403
    assert client.get(f"/api/v1/serveurs/{G2}/catalogue", headers=alice).status_code == 403
    assert client.get(f"/api/v1/serveurs/{G1}/catalogue", headers=alice).status_code == 200
    service = _h(client, "service")
    assert client.get(f"/api/v1/membres/{CAROL}/notes", headers=service).status_code == 200
    assert client.get(f"/api/v1/serveurs/{G2}/catalogue", headers=service).status_code == 200


def test_revocation(client):
    alice = _h(client, "alice")
    assert client.get("/api/v1/moi", headers=alice).status_code == 200
    conn = sqlite3.connect(client.app.state.db.chemin)
    conn.execute("UPDATE api_tokens SET revoked_at=1 WHERE user_id=?", (ALICE,))
    conn.commit()
    conn.close()
    assert client.get("/api/v1/moi", headers=alice).status_code == 401


def test_journal_et_note(client):
    alice = _h(client, "alice")
    page = client.get(f"/api/v1/membres/{ALICE}/notes", headers=alice).json()
    assert page["total"] == 2
    assert [e["oeuvre"]["titre"] for e in page["elements"]] == ["Game of Thrones", "Matrix"]
    serie, film = page["elements"]
    assert serie["en_cours"] is True and serie["vu_le"] is None
    assert film["vu_le"] == "2026-09-03" and film["note"] == 9
    assert film["oeuvre"]["genres"] == ["Action", "Science-Fiction"]
    assert film["oeuvre"]["details"] == {"runtime": 136}

    films = client.get(f"/api/v1/membres/{ALICE}/notes?type=movie&limite=1", headers=alice).json()
    assert films["total"] == 1 and len(films["elements"]) == 1
    assert client.get(f"/api/v1/membres/{ALICE}/notes?type=podcast", headers=alice).status_code == 422

    note = client.get(f"/api/v1/membres/{BOB}/notes/1", headers=alice).json()
    assert note["note"] == 6 and note["spoiler"] is True and note["oeuvre"]["id"] == 1
    assert client.get(f"/api/v1/membres/{BOB}/notes/2", headers=alice).status_code == 404


def test_profil_et_signets(client):
    alice = _h(client, "alice")
    profil = client.get(f"/api/v1/membres/{ALICE}", headers=alice).json()
    assert profil["xp"] == 1402 and profil["niveau"] == 5 and profil["titre"] == "Critique"
    assert profil["notes"] == 2 and profil["commentaires"] == 1
    assert [o["titre"] for o in profil["favoris"]] == ["Matrix"]
    signets = client.get(f"/api/v1/membres/{BOB}/signets", headers=alice).json()
    assert signets == [{"oeuvre": signets[0]["oeuvre"], "ajoute_le": 50}]
    assert signets[0]["oeuvre"]["titre"] == "Portal 2"


def test_catalogue_et_fiche(client):
    alice = _h(client, "alice")
    cat = client.get(f"/api/v1/serveurs/{G1}/catalogue?tri=moyenne", headers=alice).json()
    assert cat["total"] == 2  # Portal 2 n'est noté que par Carol, absente de G1
    assert [(e["oeuvre"]["titre"], e["moyenne"], e["nombre"]) for e in cat["elements"]] == [
        ("Matrix", 7.5, 2), ("Game of Thrones", 7.0, 1),
    ]
    trouve = client.get(f"/api/v1/serveurs/{G1}/catalogue?q=matr", headers=alice).json()
    assert [e["oeuvre"]["titre"] for e in trouve["elements"]] == ["Matrix"]

    fiche = client.get(f"/api/v1/serveurs/{G1}/oeuvres/1", headers=alice).json()
    assert fiche["moyenne"] == 7.5 and fiche["nombre"] == 2
    assert [(c["membre"]["nom"], c["note"]) for c in fiche["critiques"]] == [("Bob", 6), ("Alice", 9)]
    assert client.get(f"/api/v1/serveurs/{G1}/oeuvres/99", headers=alice).status_code == 404

    trouve = client.get("/api/v1/oeuvres?source=tmdb&source_id=603&type=movie", headers=alice).json()
    assert [o["id"] for o in trouve] == [1]
    membres = client.get(f"/api/v1/serveurs/{G1}/membres", headers=alice).json()
    assert [(mb["id"], mb["nom"]) for mb in membres] == [(str(ALICE), "Alice"), (str(BOB), "Bob")]


def test_listes(client):
    alice = _h(client, "alice")
    listes = client.get(f"/api/v1/serveurs/{G1}/listes", headers=alice).json()
    assert [(li["titre"], li["nombre"], li["types"]) for li in listes] == [("À voir", 1, ["movie", "tv"])]
    liste = client.get(f"/api/v1/serveurs/{G1}/listes/1", headers=alice).json()
    assert liste["proprietaire"]["nom"] == "Alice"
    assert [(e["oeuvre"]["titre"], e["ajoute_par"]["nom"]) for e in liste["oeuvres"]] == [("Game of Thrones", "Bob")]
    assert client.get(f"/api/v1/serveurs/{G2}/listes/1", headers=_h(client, "service")).status_code == 404


def test_tout_sous_api(client):
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/openapi.json").json()["info"]["title"] == "CRIT"
    for libre in ("/v1/sante", "/docs", "/openapi.json", "/"):  # gardés pour le site
        assert client.get(libre).status_code == 404


def test_moi_noms_des_serveurs_autorises(client):
    from core import Carnet

    async def enregistrer():
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            carnet = Carnet(db)
            await carnet.save_guild_name(G1, "Premier nom")
            await carnet.save_guild_name(G1, "Ciné entre amis")
            await carnet.save_guild_name(G2, "Serveur privé")
        finally:
            await db.close()

    asyncio.run(enregistrer())
    moi = client.get("/api/v1/moi", headers=_h(client, "alice")).json()
    assert moi["serveurs"] == [str(G1)]
    assert moi["noms_serveurs"] == {str(G1): "Ciné entre amis"}
